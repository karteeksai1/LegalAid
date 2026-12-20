import os
import asyncio
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import urlparse
import httpx
from dotenv import load_dotenv
from .core import ROOT

class ProviderError(Exception):
    pass

@dataclass
class Settings:
    pinecone_key: str
    host: str
    groq_key: str
    model: str
    embed_model: str
    rerank_model: str
    rates: dict

    @classmethod
    def load(cls):
        load_dotenv(ROOT / '.env', override=False)
        load_dotenv(ROOT / '.env.eval', override=True)
        host = os.getenv('EVAL_PINECONE_HOST', '').strip().rstrip('/')
        if host and not host.startswith('https://'): host = 'https://' + host
        if host:
            parsed = urlparse(host)
            if parsed.scheme != 'https' or not parsed.hostname or not parsed.hostname.endswith('.pinecone.io') or parsed.path or parsed.username:
                raise ValueError('EVAL_PINECONE_HOST must be an HTTPS Pinecone index host')
        rates = {}
        for name in ('embedding_tokens', 'prompt_tokens', 'completion_tokens', 'read_units', 'rerank_units'):
            val = os.getenv('EVAL_PRICE_' + name.upper())
            rates[name] = float(val) if val else None
            if rates[name] is not None and rates[name] < 0: raise ValueError('Rates must be nonnegative')
        return cls(os.getenv('PINECONE_API_KEY',''), host, os.getenv('GROQ_API_KEY',''), os.getenv('GROQ_MODEL','llama-3.3-70b-versatile'), os.getenv('EVAL_EMBED_MODEL','multilingual-e5-large'), os.getenv('EVAL_RERANK_MODEL','bge-reranker-v2-m3'), rates)

class Providers:
    def __init__(self, settings):
        self.settings = settings
        self.client = httpx.AsyncClient(timeout=httpx.Timeout(60, connect=15))
    async def close(self): await self.client.aclose()
    async def request(self, provider, path, payload):
        s = self.settings
        if provider == 'groq':
            base='https://api.groq.com/openai/v1'; headers={'Authorization': 'Bearer '+s.groq_key}
        else:
            base=s.host if provider=='index' else 'https://api.pinecone.io'
            headers={'Api-Key':s.pinecone_key, 'X-Pinecone-Api-Version':'2025-10'}
        try:
            for attempt in range(7):
                response=await self.client.post(base+path, headers=headers, json=payload)
                if response.status_code != 429 or attempt == 6:
                    break
                try:
                    delay=float(response.headers.get('retry-after', 2 ** (attempt + 1)))
                except ValueError:
                    delay=2 ** (attempt + 1)
                await asyncio.sleep(max(1, min(delay, 75)))
            response.raise_for_status()
            return response.json()
        except httpx.HTTPStatusError as e:
            # Never persist provider bodies, credentials, URLs, or headers.
            raise ProviderError(f'{provider} HTTP {e.response.status_code}') from None
        except (httpx.HTTPError, ValueError):
            raise ProviderError(f'{provider} network or response error') from None
    async def embed(self, texts, kind):
        result=await self.request('inference','/embed',{'model':self.settings.embed_model,'inputs':[{'text':t} for t in texts],'parameters':{'input_type':kind,'truncate':'END'}})
        return [x['values'] for x in result['data']], {'embedding_tokens':result.get('usage',{}).get('total_tokens',0)}
    async def upsert(self, namespace, vectors):
        return await self.request('index','/vectors/upsert',{'namespace':namespace,'vectors':vectors})
    async def query(self, namespace, document_id, vector, k):
        r=await self.request('index','/query',{'namespace':namespace,'vector':vector,'topK':k,'filter':{'document_id':{'$eq':document_id}},'includeMetadata':False})
        return [{'id':v['id'],'score':v['score']} for v in r.get('matches',[])], {'read_units':r.get('usage',{}).get('read_units',0)}
    async def rerank(self, query, documents, k):
        r=await self.request('inference','/rerank',{'model':self.settings.rerank_model,'query':query,'documents':documents,'top_n':k,'return_documents':False,'parameters':{'truncate':'END'}})
        return [{'id':documents[v['index']]['id'],'score':v['score']} for v in r['data']], {'rerank_units':r.get('usage',{}).get('rerank_units',0)}
    async def generate(self, prompt, query, context):
        r=await self.request('groq','/chat/completions',{'model':self.settings.model,'temperature':0,'max_tokens':700,'response_format':{'type':'json_object'},'messages':[{'role':'system','content':prompt},{'role':'user','content':f'Hypothesis:\n{query}\n\nContract evidence:\n{context}'}]})
        usage=r.get('usage',{})
        return r['choices'][0]['message']['content'], {k:usage.get(k,0) for k in ('prompt_tokens','completion_tokens')}
