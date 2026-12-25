"""Run directly or import search() without starting Agent."""
import json
import os
import sys
from urllib.request import Request, build_opener, ProxyHandler

def search(query, top_k=4):
    headers = {'Content-Type':'application/json'}
    if token := os.environ.get('RAG_SERVICE_TOKEN'):
        headers['Authorization'] = 'Bearer ' + token
    data = json.dumps(dict(query=query, top_k=top_k, use_cache=False)).encode()
    req = Request('http://127.0.0.1:18104/v1/business/search', data, headers)
    with build_opener(ProxyHandler({})).open(req, timeout=120) as response:
        return json.load(response)

if __name__ == '__main__':
    print(json.dumps(search(' '.join(sys.argv[1:]) or 'FC901和FC902的电池保修多久？'),
                     indent=2, ensure_ascii=False))

