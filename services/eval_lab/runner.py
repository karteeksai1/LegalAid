import asyncio
import json
import subprocess
import time
import uuid
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path
from pydantic import BaseModel, ConfigDict, Field
from typing import Literal
from .core import ROOT, PROMPT, STRATEGIES, context_for, digest, fuse, retrieval_metrics
from .providers import ProviderError

class RunConfig(BaseModel):
    model_config = ConfigDict(extra='forbid')
    split: Literal['development','held_out','all']='development'
    limit: int=Field(default=5,ge=1,le=50)
    concurrency: int=Field(default=2,ge=1,le=8)
    candidate_k: int=Field(default=20,ge=5,le=100)
    context_k: int=Field(default=5,ge=1,le=20)
    max_context_chars: int=Field(default=16000,ge=1000,le=60000)
    answer_evaluation: bool=True
    oracle: bool=False

class Answer(BaseModel):
    model_config = ConfigDict(extra='forbid',strict=True)
    label: Literal['Entailment','Contradiction','NotMentioned']
    cited_section_ids: list[str]
    explanation: str

def now(): return datetime.now(timezone.utc).isoformat()

def code_version():
    paths=sorted((ROOT/'services/eval_lab').rglob('*.py')) + sorted((ROOT/'services/eval_lab/static').glob('*'))
    return digest({str(p.relative_to(ROOT)):digest(p.read_bytes()) for p in paths if p.is_file()})

class Runner:
    def __init__(self,dataset,store,provider):
        self.data=dataset;self.store=store;self.provider=provider;self.tasks=set();self.lock=asyncio.Lock()
        self.namespace='legalaid-eval-'+digest({'corpus':dataset.corpus_version,'model':provider.settings.embed_model,'unit':'source-span-v1','host':provider.settings.host})[:20]
    def launch(self,coro):
        task=asyncio.create_task(coro);self.tasks.add(task);task.add_done_callback(self.tasks.discard)
    def ready(self,answer=False):
        s=self.provider.settings
        missing=[]
        if not s.pinecone_key:missing.append('PINECONE_API_KEY')
        if not s.host:missing.append('EVAL_PINECONE_HOST')
        if answer and not s.groq_key:missing.append('GROQ_API_KEY')
        return missing
    def index_state(self): return self.store.get('index-'+self.namespace)
    async def index(self,job):
        usage=Counter()
        try:
            sections=[(doc['document_id'],s) for doc in self.data.docs.values() for s in doc['sections'] if s['text'].strip()]
            job['total']=len(sections)
            for start in range(0,len(sections),32):
                batch=sections[start:start+32]
                vectors,u=await self.provider.embed([s['text'] for _,s in batch],'passage');usage.update(u)
                if len(vectors)!=len(batch):raise ProviderError('Embedding batch length mismatch')
                await self.provider.upsert(self.namespace,[{'id':s['section_id'],'values':v,'metadata':{'document_id':did,'corpus_version':self.data.corpus_version}} for (did,s),v in zip(batch,vectors)])
                job.update(completed=start+len(batch),usage=dict(usage));self.store.save('index',job)
            # Pinecone is eventually consistent. Verify each document has all IDs before enabling runs.
            for attempt in range(12):
                good=True
                for doc in self.data.docs.values():
                    ids=[s['section_id'] for s in doc['sections'] if s['text'].strip()]
                    # Fetch uses GET. Only safe IDs and namespace from our fixed corpus.
                    r=await self.provider.client.get(self.provider.settings.host+'/vectors/fetch',params=[('namespace',self.namespace)]+[('ids',i) for i in ids],headers={'Api-Key':self.provider.settings.pinecone_key,'X-Pinecone-Api-Version':'2025-10'})
                    if r.status_code!=200:raise ProviderError(f'index readiness HTTP {r.status_code}')
                    if set(r.json().get('vectors',{}))!=set(ids):good=False;break
                if good:break
                await asyncio.sleep(5)
            if not good:raise ProviderError('Index has not become consistent; retry indexing')
            job.update(status='completed',finished_at=now(),usage=dict(usage))
        except asyncio.CancelledError:
            job.update(status='interrupted');raise
        except Exception as e:
            job.update(status='failed',error=str(e) if isinstance(e,ProviderError) else type(e).__name__)
        finally:self.store.save('index',job)
    def new_run(self,config):
        pool=[c for c in self.data.cases if config.split=='all' or c['split']==config.split]
        # Round-robin labels so small smoke runs include abstention and contradiction.
        buckets=[[c for c in pool if c['expected_label']==label] for label in ('Entailment','Contradiction','NotMentioned')]
        cases=[bucket[i] for i in range(max(map(len,buckets))) for bucket in buckets if i<len(bucket)][:config.limit]
        s=self.provider.settings
        item={'id':uuid.uuid4().hex,'status':'queued','created_at':now(),'config':config.model_dump(),'case_ids':[c['question_id'] for c in cases],'total':len(cases)*(3+int(config.oracle)),'completed':0,'results':[],'summary':{},'versions':{'dataset':self.data.version,'corpus':self.data.corpus_version,'index_namespace':self.namespace,'index_host':s.host,'prompt':digest(PROMPT),'prompt_text':PROMPT,'answer_model':s.model,'embedding_model':s.embed_model,'rerank_model':s.rerank_model,'code':code_version(),'evaluator':digest((ROOT/'evals/golden_v2/score.py').read_bytes()),'config':digest(config.model_dump()),'prices_per_unit':s.rates},'evaluator_cost_usd':0.0}
        self.store.save('run',item);self.launch(self.execute(item,cases,config));return item
    async def execute(self,item,cases,config):
        item['status']='running';self.store.save('run',item)
        semaphore=asyncio.Semaphore(config.concurrency)
        async def case_job(c,i):
            async with semaphore:
                # Rotate strategy order to reduce systematic warm-up/order bias.
                modes=list(STRATEGIES[i%3:]+STRATEGIES[:i%3])+(['oracle'] if config.oracle else [])
                for mode in modes:
                    result=await self.one(c,mode,config)
                    item['results'].append(result);item['completed']+=1
                    item['summary']=summarize(item['results'])
                    self.store.save('run',item)
        try:
            await asyncio.gather(*(case_job(c,i) for i,c in enumerate(cases)))
            item['status']='completed_with_errors' if any(r['error'] for r in item['results']) else 'completed'
        except asyncio.CancelledError:
            item['status']='interrupted';raise
        except Exception as e:item.update(status='failed',error=type(e).__name__)
        finally:item['finished_at']=now();self.store.save('run',item)
    async def one(self,c,mode,config):
        started=time.perf_counter(); spans=[]; usage=Counter(); ranking=[]; vector=[]; selected=[]; skipped=[]
        result={'question_id':c['question_id'],'category':c['category'],'strategy':mode,'error':None,'metrics':{},'expected_label':c['expected_label'],'prediction':None,'trace':spans,'failure_categories':[]}
        async def stage(name,fn,inputs=None):
            span={'name':name,'input':inputs,'started_at':now()};spans.append(span);t=time.perf_counter()
            try:
                output=await fn();span['output']=output;return output
            except Exception as e:span['error']=str(e) if isinstance(e,ProviderError) else type(e).__name__;raise
            finally:span['duration_ms']=round((time.perf_counter()-t)*1000,2)
        try:
            query=' '.join(c['question'].split())
            spans.append({'name':'query_preprocessing','input':c['question'],'output':query,'duration_ms':0})
            if mode=='oracle':ranking=[{'id':s,'score':1} for s in c['relevant_source_sections']]
            else:
                embedded,u=await stage('embedding',lambda:self.provider.embed([query],'query'),{'query':query})
                # Do not persist thousands of floating point values in traces.
                spans[-1]['output']={'dimensions':len(embedded[0]),'usage':u,'input_truncation_policy':'END'};usage.update(u)
                vector,u=await stage('vector_retrieval',lambda:self.provider.query(self.namespace,c['document_id'],embedded[0],config.candidate_k),{'document_id':c['document_id'],'top_k':config.candidate_k});usage.update(u)
                valid={s['section_id'] for s in self.data.docs[c['document_id']]['sections']}
                if not vector or any(r['id'] not in valid for r in vector):raise ProviderError('Empty or incompatible index results; reindex corpus')
                ranking=vector
                if mode!='vector':
                    t=time.perf_counter();lexical=self.data.lexical[c['document_id']].search(query,config.candidate_k)
                    spans.append({'name':'lexical_retrieval','output':lexical,'duration_ms':round((time.perf_counter()-t)*1000,2)})
                    ranking=fuse(vector,lexical,config.candidate_k)
                    spans.append({'name':'fusion','method':'RRF k=60 equal weights','output':ranking,'duration_ms':0})
                if mode=='hybrid_rerank':
                    before=ranking
                    ranking,u=await stage('reranking',lambda:self.provider.rerank(query,[{'id':r['id'],'text':self.data.sections[r['id']]['text']} for r in ranking],config.candidate_k),{'candidate_ids':[r['id'] for r in ranking],'input_truncation_policy':'END'});usage.update(u)
                    if not {r['id'] for r in ranking}.issubset({r['id'] for r in before}):raise ProviderError('Reranker returned an unknown candidate')
                    if set(c['relevant_source_sections']) & {r['id'] for r in before[:5]} and not set(c['relevant_source_sections']) & {r['id'] for r in ranking[:5]}:result['failure_categories'].append('reranking_loss')
            result['metrics'].update(retrieval_metrics(ranking,c['relevant_source_sections']))
            if mode=='oracle':result['metrics'].update(hit_at_5=None,recall_at_5=None,mrr=None)
            context,selected,skipped=context_for(ranking,self.data.sections,config.context_k,config.max_context_chars)
            spans.append({'name':'context_assembly','selected_ids':selected,'skipped_ids':skipped,'context':context,'characters':len(context),'duration_ms':0})
            if c['relevant_source_sections'] and not set(c['relevant_source_sections']) & {r['id'] for r in ranking[:5]}:result['failure_categories'].append('retrieval_miss')
            if set(skipped)&set(c['relevant_source_sections']):result['failure_categories'].append('context_truncation')
            if config.answer_evaluation:
                raw,u=await stage('generation',lambda:self.provider.generate(PROMPT,query,context),{'model':self.provider.settings.model,'temperature':0});usage.update(u)
                try:answer=Answer.model_validate_json(raw)
                except Exception:raise ProviderError('Invalid structured answer') from None
                result['prediction']=answer.model_dump()
                if not set(answer.cited_section_ids)<=set(selected):result['failure_categories'].append('citation_failure')
                t=time.perf_counter()
                try:
                    # Reuse the published-dataset scorer. Filter its per-case output for this case.
                    predictions={c['question_id']:{**answer.model_dump(),'retrieved_section_ids':[r['id'] for r in ranking]}}
                    scored=self.data.scorer.score(predictions)
                    metrics=next(r for r in scored['results'] if r['question_id']==c['question_id'])
                    for k,v in metrics.items():
                        if k not in ('question_id','category','error','hit_at_5','recall_at_5','mrr'):result['metrics'][k]=v
                    result['metrics']['context_citation_validity']=len(set(answer.cited_section_ids)&set(selected))/len(set(answer.cited_section_ids)) if answer.cited_section_ids else None
                except Exception:result['error']={'stage':'evaluator','type':'EvaluatorError'}
                spans.append({'name':'validation','output':result['metrics'],'duration_ms':round((time.perf_counter()-t)*1000,2)})
                if answer.label!=c['expected_label']:result['failure_categories'].append('generation_error' if set(selected)&set(c['relevant_source_sections']) or not c['relevant_source_sections'] else 'insufficient_context')
        except Exception as e:
            result['error']={'stage':spans[-1]['name'] if spans else 'application','type':str(e) if isinstance(e,ProviderError) else type(e).__name__}
            if config.answer_evaluation:result['metrics'].setdefault('label_correct',0)
            if mode!='oracle':
                for k,v in retrieval_metrics(ranking,c['relevant_source_sections']).items():result['metrics'].setdefault(k,v)
        result.update(latency_ms=round((time.perf_counter()-started)*1000,2),usage=dict(usage),retrieved_ids=[r['id'] for r in ranking],selected_ids=selected)
        rates=self.provider.settings.rates
        missing=[k for k,v in usage.items() if v and rates.get(k) is None]
        result['estimated_cost_usd']=None if missing or result['error'] else sum(v*(rates.get(k) or 0) for k,v in usage.items())
        result['cost_missing_rates']=missing
        return result

def summarize(results):
    summaries={}
    for mode in sorted({r['strategy'] for r in results}):
        rows=[r for r in results if r['strategy']==mode];keys={k for r in rows for k in r['metrics']}
        metrics={}
        for k in keys:
            values=[r['metrics'][k] for r in rows if r['metrics'].get(k) is not None]
            metrics[k]={'value':sum(values)/len(values) if values else None,'n':len(values)}
        lat=sorted(r['latency_ms'] for r in rows)
        summaries[mode]={'cases':len(rows),'errors':sum(r['error'] is not None for r in rows),'metrics':metrics,'latency_p50_ms':lat[len(lat)//2],'latency_p95_ms':lat[min(len(lat)-1,int(len(lat)*.95))],'estimated_cost_usd':sum(r['estimated_cost_usd'] for r in rows) if all(r['estimated_cost_usd'] is not None for r in rows) else None,'categories':{cat:{'cases':len(sub),'accuracy':sum(r['metrics'].get('label_correct',0) for r in sub)/len(sub) if any('label_correct' in r['metrics'] for r in sub) else None} for cat in sorted({r['category'] for r in rows}) if (sub:=[r for r in rows if r['category']==cat])}}
    return summaries
