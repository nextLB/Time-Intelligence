"""Small deterministic acceptance suite over the demo HTTP API."""
import json
import sys
import statistics
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent/'examples'))
from search import search

def evaluate(case):
    start = time.perf_counter()
    response = search(case['query'])
    hits = response['hits']
    texts = [(h['citation']['source']+' '+h['text']).lower().replace(' ','') for h in hits]
    ranks = [next((i for i,t in enumerate(texts,1)
                   if all(word.lower() in t for word in group)), None) for group in case['terms']]
    ok = response['status']==case['status'] and (all(ranks) if ranks else not hits)
    return dict(query=case['query'],passed=ok,expected=case['status'],actual=response['status'],
                ranks=ranks,ms=round((time.perf_counter()-start)*1000),
                sources=[h['citation']['source'] for h in hits])

if __name__=='__main__':
    cases = json.loads((HERE.parent/'examples/cases.json').read_text(encoding='utf8'))
    rows = []
    for c in cases:
        r = evaluate(c)
        rows.append(r)
        if not r['passed']:
            print('FAIL',r,flush=True)
    ranks = [i for r in rows for i in r['ranks']]
    summary = dict(total=len(rows), passed=sum(r['passed'] for r in rows),
                   evidence_groups=len(ranks),top1=sum(i==1 for i in ranks),
                   top4=sum(bool(i) for i in ranks),
                   mrr4=round(statistics.mean(1/i if i else 0 for i in ranks),3),
                   median_ms=statistics.median(r['ms'] for r in rows))
    print(summary)
    (HERE/'latest.json').write_text(json.dumps(dict(summary=summary,details=rows),
                                    ensure_ascii=False,indent=2),encoding='utf8')
    sys.exit(int(summary['passed']!=len(rows)))

