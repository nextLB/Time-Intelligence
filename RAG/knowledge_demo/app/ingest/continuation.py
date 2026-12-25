"""Conservative continuation detection for known column schemas."""
import re

def repair(pages):
    prior=None
    for pg in pages:
        blocks=pg['blocks']
        tables=[b for b in blocks if b.get('type')=='table' and b.get('bbox')]
        tables.sort(key=lambda b:b['bbox'][1])
        last=None
        for b in tables:
            lines=b['text'].strip().splitlines()
            if len(lines)<2 or not re.fullmatch(r'[ |:\-]+',lines[1]):
                continue
            head=lines[0].replace('<br>','')
            count=head.count('|')
            box=b['bbox']
            page=pg['page']
            if head.startswith(('|模块|检修部位|建议检修时间|','|机型|厂商|最大起飞重量|')):
                title=head
                sep=lines[1]
                rows=lines[2:]
            elif b is tables[0] and prior:
                pn,prev,title,sep=prior
                if (page!=pn+1 or box[1]>100 or prev[3]<450 or
                    abs(box[0]-prev[0])+abs(box[2]-prev[2])>4 or
                    count!=title.count('|') or not re.search(r'检查|更换|开伞|[0-9]\s*(?:kg|千克)',head,re.I)):
                    continue
                rows=[lines[0]]+lines[2:]
            else:
                continue
            if not rows or any(r.count('|')!=count for r in rows):
                continue
            b['rows_v5']=[r.replace('<br>','') for r in rows]
            b['header_v5']=title+'\n'+sep+'\n'
            b['text']=b['header_v5']+'\n'.join(b['rows_v5'])
            last=(page,box,title,sep)
        prior=last
        if any('rows_v5' in b for b in blocks):
            blocks.sort(key=lambda b:(b.get('bbox') or [0,9999])[1])
