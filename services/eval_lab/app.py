import asyncio
from contextlib import asynccontextmanager
from pathlib import Path
from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from .core import Dataset, ROOT
from .providers import Settings, Providers
from .store import Store
from .runner import Runner, RunConfig, now

@asynccontextmanager
async def lifespan(app):
    data=Dataset();store=Store(ROOT/'work/eval_lab/results.sqlite3');store.recover()
    provider=Providers(Settings.load());app.state.runner=Runner(data,store,provider)
    yield
    tasks=list(app.state.runner.tasks)
    for t in tasks:t.cancel()
    await asyncio.gather(*tasks,return_exceptions=True)
    await provider.close()

app=FastAPI(title='LegalAid · RAG Quality Lab',lifespan=lifespan)
STATIC=Path(__file__).parent/'static'
app.mount('/static',StaticFiles(directory=STATIC),name='static')

@app.middleware('http')
async def same_origin(request:Request,call_next):
    # Browser-local app. Reject cross-origin writes to prevent drive-by paid API calls.
    if request.method not in ('GET','HEAD','OPTIONS'):
        origin=request.headers.get('origin')
        if origin and origin!=str(request.base_url).rstrip('/'):
            return JSONResponse({'detail':'Cross-origin writes are disabled'},status_code=403)
    return await call_next(request)

@app.get('/')
def home():return FileResponse(STATIC/'index.html')

@app.get('/api/status')
def status():
    r=app.state.runner;s=r.provider.settings
    return {'dataset_version':r.data.dataset['version'],'cases':len(r.data.cases),'documents':len(r.data.docs),'sections':len(r.data.sections),'namespace':r.namespace,'index':r.index_state(),'missing':r.ready(),'answer_missing':r.ready(True),'models':{'embedding':s.embed_model,'answer':s.model,'rerank':s.rerank_model},'cost_rates_configured':all(v is not None for v in s.rates.values())}

@app.get('/api/dataset')
def dataset():return app.state.runner.data.cases

@app.get('/api/documents/{document_id}')
def document(document_id:str):
    doc=app.state.runner.data.docs.get(document_id)
    if not doc:raise HTTPException(404,'Document not found')
    return doc

@app.post('/api/index',status_code=202)
async def index():
    r=app.state.runner
    async with r.lock:
        if r.tasks:raise HTTPException(409,'Wait for the active job to finish')
        if missing:=r.ready():raise HTTPException(400,'Configure '+', '.join(missing)+' and restart the lab')
        job={'id':'index-'+r.namespace,'namespace':r.namespace,'status':'running','created_at':now(),'total':sum(bool(s['text'].strip()) for s in r.data.sections.values()),'completed':0,'corpus_version':r.data.corpus_version}
        r.store.save('index',job);r.launch(r.index(job));return job

@app.post('/api/runs',status_code=202)
async def run(config:RunConfig):
    r=app.state.runner
    if config.context_k>config.candidate_k:raise HTTPException(422,'Context count cannot exceed candidate count')
    async with r.lock:
        if r.tasks:raise HTTPException(409,'Wait for the active job to finish')
        if missing:=r.ready(config.answer_evaluation):raise HTTPException(400,'Configure '+', '.join(missing)+' and restart the lab')
        state=r.index_state()
        if not state or state['status']!='completed':raise HTTPException(409,'Index and verify the corpus first')
        return r.new_run(config)

@app.get('/api/runs')
def runs():
    return [{k:v for k,v in item.items() if k!='results'} for item in app.state.runner.store.list('run')]

@app.get('/api/runs/{run_id}')
def get_run(run_id:str):
    result=app.state.runner.store.get(run_id)
    if not result or 'results' not in result:raise HTTPException(404,'Run not found')
    return result

@app.get('/api/runs/{run_id}/export')
def export_run(run_id:str):
    return JSONResponse(get_run(run_id),headers={'Content-Disposition':f'attachment; filename="{run_id}.json"'})

@app.get('/api/compare')
def compare(baseline:str,candidate:str,accuracy_drop:float=.05,recall_drop:float=.05):
    if not 0<=accuracy_drop<=1 or not 0<=recall_drop<=1:raise HTTPException(422,'Thresholds must be between 0 and 1')
    a,b=get_run(baseline),get_run(candidate)
    keys=('dataset','corpus','prompt','answer_model','embedding_model','rerank_model','config')
    incompatible=[k for k in keys if a['versions'][k]!=b['versions'][k]]
    if a['case_ids']!=b['case_ids']:incompatible.append('case_ids')
    if incompatible:raise HTTPException(409,'Comparison differs in '+', '.join(incompatible))
    if not a['status'].startswith('completed') or not b['status'].startswith('completed'):raise HTTPException(409,'Both runs must be complete')
    reports=[]
    for mode in a['summary'].keys() & b['summary'].keys():
        for metric,threshold in [('label_correct',accuracy_drop),('recall_at_5',recall_drop)]:
            x=a['summary'][mode]['metrics'].get(metric,{}).get('value');y=b['summary'][mode]['metrics'].get(metric,{}).get('value')
            reports.append({'strategy':mode,'metric':metric,'baseline':x,'candidate':y,'delta':y-x if x is not None and y is not None else None,'regression':y<x-threshold if x is not None and y is not None else None,'threshold':threshold})
    return {'baseline':baseline,'candidate':candidate,'reports':reports,'threshold_policy':'User-configurable provisional thresholds; calibrate against repeated baseline runs'}
