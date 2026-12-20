import asyncio
from types import SimpleNamespace
from services.eval_lab.core import Dataset, BM25, fuse, context_for, retrieval_metrics
from services.eval_lab.runner import Runner, RunConfig
from services.eval_lab.store import Store


def test_bm25_and_fusion():
    rows=[{'section_id':'a','text':'Confidential information must be returned.'},{'section_id':'b','text':'This agreement starts today.'}]
    assert BM25(rows).search('returned confidential',5)[0]['id']=='a'
    assert BM25(rows).search('zzzz',5)==[]
    assert fuse([{'id':'a'}],[{'id':'b'},{'id':'a'}],2)[0]['id']=='a'


def test_metrics_and_budget():
    assert retrieval_metrics([{'id':'x'},{'id':'b'}],['a','b'])=={'hit_at_5':1,'recall_at_5':.5,'mrr':.5}
    assert retrieval_metrics([],[])['recall_at_5'] is None
    text,ids,skipped=context_for([{'id':'a'}],{'a':{'text':'a'*100}},5,20)
    assert text=='' and ids==[] and skipped==['a']


def test_recovery(tmp_path):
    store=Store(tmp_path/'db.sqlite');store.save('run',{'id':'x','status':'running'});store.recover()
    assert store.get('x')['status']=='interrupted'

class FakeProvider:
    def __init__(self,data,fail=False):
        self.data=data;self.fail=fail
        self.settings=SimpleNamespace(embed_model='fake-embed',rerank_model='fake-rerank',model='fake-answer',host='fake',pinecone_key='test',groq_key='test',rates={})
    async def embed(self,texts,kind):return [[.1,.2]],{'embedding_tokens':10}
    async def query(self,namespace,doc,vector,k):
        if self.fail:raise RuntimeError('sensitive exception must not persist')
        return [{'id':s['section_id'],'score':1} for s in self.data.docs[doc]['sections'][:k]],{'read_units':1}
    async def rerank(self,query,documents,k):return [{'id':s['id'],'score':1} for s in reversed(documents)],{'rerank_units':1}
    async def generate(self,prompt,query,context):return '{"label":"NotMentioned","cited_section_ids":[],"explanation":"No evidence"}',{'prompt_tokens':30,'completion_tokens':10}


def test_three_strategy_run_and_failures(tmp_path):
    async def exercise():
        data=Dataset();store=Store(tmp_path/'db.sqlite');provider=FakeProvider(data);r=Runner(data,store,provider)
        config=RunConfig(limit=1,answer_evaluation=True)
        item=r.new_run(config)
        await asyncio.gather(*list(r.tasks))
        saved=store.get(item['id'])
        assert saved['status']=='completed'
        assert {x['strategy'] for x in saved['results']}=={'vector','hybrid','hybrid_rerank'}
        for result in saved['results']:
            assert result['estimated_cost_usd'] is None
            assert result['prediction']['label']=='NotMentioned'
            assert 'context_assembly' in [s['name'] for s in result['trace']]
        r.provider=FakeProvider(data,True)
        failed=await r.one(data.cases[0],'vector',config)
        assert failed['error']['type']=='RuntimeError'
        assert 'sensitive' not in str(failed)
        assert failed['metrics']['label_correct']==0
    asyncio.run(exercise())


def test_no_labels_in_provider_context(tmp_path):
    data=Dataset()
    for doc in data.docs.values():
        assert 'expected_label' not in doc
        assert all(set(s)=={'section_id','start','end','text'} for s in doc['sections'])


def test_api_preflight_and_origin(tmp_path,monkeypatch):
    from fastapi.testclient import TestClient
    from services.eval_lab import app as module
    from services.eval_lab.providers import Settings
    monkeypatch.setattr(module,'Store',lambda _:Store(tmp_path/'api.sqlite'))
    monkeypatch.setattr(Settings,'load',classmethod(lambda cls:Settings('','','','model','embed','rerank',{})))
    with TestClient(module.app) as client:
        assert client.get('/').status_code==200
        assert client.get('/api/status').json()['cases']==50
        assert client.post('/api/runs',json={}).status_code==400
        assert client.post('/api/index',json={},headers={'Origin':'https://untrusted.example'}).status_code==403
        assert client.post('/api/runs',json={'concurrency':99}).status_code==422


def test_provider_http_contract():
    import httpx
    from services.eval_lab.providers import Providers, Settings, ProviderError
    seen=[]
    def handler(request):
        import json
        body=json.loads(request.content);seen.append((request.url.path,body))
        if request.url.path=='/embed':return httpx.Response(200,json={'data':[{'values':[.2,.4]}],'usage':{'total_tokens':3}})
        if request.url.path=='/query':return httpx.Response(200,json={'matches':[{'id':'a','score':.9}],'usage':{'read_units':1}})
        if request.url.path=='/rerank':return httpx.Response(200,json={'data':[{'index':1,'score':.8}],'usage':{'rerank_units':1}})
        return httpx.Response(401,json={'error':'private API response with key abc'})
    async def exercise():
        p=Providers(Settings('secret','https://index.pinecone.io','secret','m','e','r',{}))
        await p.client.aclose();p.client=httpx.AsyncClient(transport=httpx.MockTransport(handler))
        assert (await p.embed(['test'],'query'))[0]==[[.2,.4]]
        assert (await p.query('namespace','doc',[.2,.4],5))[0][0]['id']=='a'
        assert (await p.rerank('query',[{'id':'a','text':'a'},{'id':'b','text':'b'}],2))[0][0]['id']=='b'
        try:await p.generate('p','q','c')
        except ProviderError as e:assert str(e)=='groq HTTP 401'
        else:assert False,'Expected provider failure'
        await p.close()
    asyncio.run(exercise())
    assert seen[1][1]['filter']=={'document_id':{'$eq':'doc'}}
    assert seen[1][1]['namespace']=='namespace'
