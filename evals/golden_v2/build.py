"""Reproduce the 50-case benchmark from the pinned ContractNLI release archive."""
import hashlib,json,pathlib,sys,zipfile
ROOT=pathlib.Path(__file__).resolve().parent
sha=lambda b:hashlib.sha256(b).hexdigest()
def build(archive):
 raw=pathlib.Path(archive).read_bytes()
 assert sha(raw)=='e03fc77bbf8b53e2976a250e81d8a294bc3d5e5fb014521e477dee9340d6287b', 'Unexpected upstream archive version'
 z=zipfile.ZipFile(archive)
 cases=[]; corpus=[]; used=set(); category_counts={}
 for split,upstream,quotas in [('development','train',{'Entailment':14,'Contradiction':14,'NotMentioned':7}),('held_out','test',{'Entailment':6,'Contradiction':6,'NotMentioned':3})]:
  data=json.loads(z.read(f'contract-nli/{upstream}.json'))
  for choice,count in quotas.items():
   for _ in range(count):
    candidates=[]
    for doc in data['documents']:
     digest=sha(doc['text'].encode())
     if digest in used: continue
     for key,a in doc['annotation_sets'][0]['annotations'].items():
      if a['choice']==choice:
       candidates.append((category_counts.get(key,0),sha(f"{doc['id']}:{key}".encode()),doc,key,a))
    _,_,doc,key,a=min(candidates,key=lambda x:x[:2]); digest=sha(doc['text'].encode());used.add(digest); category_counts[key]=category_counts.get(key,0)+1
    did=f"cnli-{doc['id']}"; sections=[]
    for i,(start,end) in enumerate(doc['spans']):
     assert 0<=start<end<=len(doc['text'])
     sections.append({'section_id':f'{did}:span-{i:04d}','start':start,'end':end,'text':doc['text'][start:end]})
    corpus.append({'document_id':did,'document_version':digest,'upstream_split':upstream,'source_url':doc.get('url'),'filename':doc['file_name'],'text':doc['text'],'sections':sections})
    evidence=[sections[i] for i in a['spans']]
    assert bool(evidence)==(choice!='NotMentioned')
    hypothesis=data['labels'][key]['hypothesis']
    cases.append({'question_id':f"LEG2-{len(cases)+1:03d}",'split':split,'category':data['labels'][key]['short_description'],'document_id':did,'document_version':digest,'question':hypothesis,'task':'Classify the hypothesis against the complete contract and cite supporting source sections.','expected_label':choice,'expected_behavior':'abstain' if choice=='NotMentioned' else 'answer','required_facts':[{'field':'label','equals':choice}],'forbidden_claims':[{'field':'label','equals':v} for v in quotas if v!=choice],'relevant_source_sections':[s['section_id'] for s in evidence],'evidence':evidence,'applicable_dates':{'as_of':None,'status':'Historical source snapshot; effective dates not independently verified'},'provenance':{'dataset':'ContractNLI','hypothesis_id':key,'document_id':doc['id'],'split':upstream,'label_status':'Published annotation retained unchanged; no new legal expert review'}})
 manifest={'dataset_id':'legalaid-golden','version':'2.0.0','created_date':'2026-12-20','source_url':'https://stanfordnlp.github.io/contract-nli/resources/contract-nli.zip','archive_sha256':sha(raw),'license':'CC-BY-4.0','selection':'Deterministic category-balanced greedy selection; unique document content per case; 35 development and 15 held-out; original train/test boundary retained','cases':cases}
 for name,obj in [('dataset.json',manifest),('corpus.json',corpus)]:
  (ROOT/name).write_text(json.dumps(obj,ensure_ascii=False,indent=2)+'\n')
 for name in ['LICENSE','TERMS']:(ROOT/name).write_bytes(z.read('contract-nli/'+name))
 print(json.dumps({'cases':len(cases),'documents':len(corpus),'categories':len(category_counts),'archive_sha256':sha(raw)}))
if __name__=='__main__':build(sys.argv[1])
