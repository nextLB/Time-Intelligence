from pathlib import Path
import re
# 使用实际分词器核算标题与正文的总长度，宽表按字段拆分并保留行标识。
def expand(parts,title,header,tok,limit):
    for p in parts:
        body=p['body'].strip()
        prefix=header(title,p['section'])+'\n'
        def size(s):
            return len(tok.encode(prefix+s).ids)
        if size(body)<=limit:
            yield p
            continue
        if p.get('structured'):
            head,sep,row=body.split('\n',2)
            cells=row.strip('|').split('|')
            names=head.strip('|').split('|')
            label=' | '.join(cells[:2])+'\n'
            groups=[]
            for name,value in zip(names[2:],cells[2:],strict=True):
                if size(label+name+'：'+value)>limit:
                    raise ValueError('oversized field '+name)
                line=name+'：'+value
                if groups and size(label+groups[-1]+'\n'+line)<=limit:
                    groups[-1]+='\n'+line
                else:
                    groups.append(line)
            for group in groups:
                yield dict(p,body=label+group)
            continue
        match=re.match(r'\|[^\n]+\n[ |:\-]+\n',body)
        repeat=match.group() if match else ''
        rest=body[len(repeat):]
        if size(repeat)>=limit-16:
            repeat,rest='',body
        pieces=[]
        while rest:
            enc=tok.encode(prefix+repeat+rest)
            if len(enc.ids)<=limit:
                pieces.append(rest)
                break
            end=enc.offsets[limit-2][1]-len(prefix+repeat)
            end=max(1,min(end,len(rest)-1))
            while size(repeat+rest[:end].strip())>limit:
                end-=1
                if not end: raise ValueError(title)
            for sep in ('\n','。','；','，',' '):
                cut=rest.rfind(sep,0,end)+1
                if cut>=(1 if repeat else end*0.55):
                    end=cut
                    break
            if len(rest[end:].strip())<40 and len(rest)>80:
                target=min(end,len(rest)//2)
                boundary=max(rest.rfind(sep,30,target) for sep in ('。','；','，',' ','\n'))
                end=boundary+1 if boundary>=30 else target
            pieces.append(rest[:end])
            rest=rest[end:]
        assert repeat+''.join(pieces)==body
        for piece in pieces:
            if piece.strip():
                yield dict(p,body=repeat+piece.strip())

