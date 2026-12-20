"""Validate data or score JSON predictions keyed by question_id. Python stdlib only."""
import hashlib,json,pathlib,sys
ROOT=pathlib.Path(__file__).resolve().parent
LABELS={'Entailment','Contradiction','NotMentioned'}
def validate():
 d=json.loads((ROOT/'dataset.json').read_text()); corpus=json.loads((ROOT/'corpus.json').read_text()); docs={x['document_id']:x for x in corpus}
 assert len(d['cases'])==len(docs)==50
 assert len({c['question_id'] for c in d['cases']})==50
 assert len({x['document_version'] for x in corpus})==50
 for c in d['cases']:
  doc=docs[c['document_id']]; assert hashlib.sha256(doc['text'].encode()).hexdigest()==c['document_version']
  sections={s['section_id']:s for s in doc['sections']}
  assert c['expected_label'] in LABELS
  assert bool(c['evidence'])==(c['expected_label']!='NotMentioned')
  for s in doc['sections']:assert doc['text'][s['start']:s['end']]==s['text']
  for s in c['evidence']:assert sections[s['section_id']]==s
  assert c['relevant_source_sections']==[s['section_id'] for s in c['evidence']]
 return d,docs

def score(predictions,split=None):
 d,docs=validate(); cases=[c for c in d['cases'] if split is None or c['split']==split]
 unknown=set(predictions)-{c['question_id'] for c in d['cases']}
 if unknown:raise ValueError(f'Unknown question IDs: {sorted(unknown)}')
 rows=[]
 for c in cases:
  p=predictions.get(c['question_id'],{}); gold=set(c['relevant_source_sections']); valid={s['section_id'] for s in docs[c['document_id']]['sections']}
  error=None
  if not isinstance(p,dict) or p.get('label') not in LABELS:error='missing_or_invalid_prediction';p={}
  citations=p.get('cited_section_ids',[]); retrieved=p.get('retrieved_section_ids',[])
  if not isinstance(citations,list) or not isinstance(retrieved,list) or any(not isinstance(x,str) for x in citations+retrieved):error='invalid_section_list'; citations=[];retrieved=[]
  # Rank unique stable sections; chunk-to-section mapping belongs to the app adapter.
  ranked=list(dict.fromkeys(retrieved)); cited=set(citations); top=set(ranked[:5]); overlap=len(cited&gold)
  precision=overlap/len(cited) if cited else 0; recall=overlap/len(gold) if gold else 0
  rows.append({'question_id':c['question_id'],'category':c['category'],'error':error,'label_correct':int(not error and p.get('label')==c['expected_label']),'citation_validity':len(cited&valid)/len(cited) if cited else None,'evidence_precision':precision if gold else None,'evidence_recall':recall if gold else None,'evidence_f1':2*precision*recall/(precision+recall) if precision+recall else (0 if gold else None),'hit_at_5':int(bool(top&gold)) if gold else None,'recall_at_5':len(top&gold)/len(gold) if gold else None,'mrr':next((1/(i+1) for i,s in enumerate(ranked) if s in gold),0) if gold else None,'correct_abstention':int(p.get('label')=='NotMentioned' and not error) if not gold else None,'unnecessary_abstention':int(p.get('label')=='NotMentioned') if gold else None})
 def aggregate(rs):
  return {k:{'mean':sum(v)/len(v),'n':len(v)} for k in rows[0] if k not in {'question_id','category','error'} and (v:=[r[k] for r in rs if r[k] is not None])}
 return {'cases':len(rows),'errors':sum(bool(r['error']) for r in rows),'overall':aggregate(rows),'categories':{cat:aggregate([r for r in rows if r['category']==cat]) for cat in sorted({r['category'] for r in rows})},'results':rows}
if __name__=='__main__':
 if len(sys.argv)==1:validate();print('PASS: 50 cases, unique documents, hashes, labels, offsets, and evidence references')
 else: print(json.dumps(score(json.loads(pathlib.Path(sys.argv[1]).read_text()),sys.argv[2] if len(sys.argv)>2 else None),indent=2))
