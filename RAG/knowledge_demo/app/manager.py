"""Versioned source files, incremental embedding, two isolated Milvus slots."""
from pathlib import Path
import copy,hashlib,json,os,re,shutil,sqlite3,threading,time,uuid,zipfile
import numpy as np
from ingest.config import ROOT,load_config
from ingest.index import ensure_collection,_milvus_row,Encoder
from ingest.scan import scan,sha256_file
from ingest.extract import run_extract
from ingest.clean import run_clean
from ingest.chunk import run_chunk
from service.engine import Engine
from business import Business

RUNTIME=ROOT.parent/'runtime'
RUNTIME.mkdir(exist_ok=True)
VERS=RUNTIME/'versions'
BACK=RUNTIME/'backups'
JOBS=RUNTIME/'jobs'
HEAD=RUNTIME/'active.json'
for d in [VERS,BACK,JOBS]:d.mkdir(exist_ok=True)
gate=threading.Lock()
fileguard=threading.RLock()
def stamp():return time.strftime('%Y%m%d-%H%M%S')+'-'+uuid.uuid4().hex[:8]
def save(path,value):
    t=path.with_suffix('.tmp')
    t.write_text(json.dumps(value,ensure_ascii=False,indent=2),encoding='utf8')
    with fileguard:
        for retry in range(25):
            try:
                os.replace(t,path)
                return
            except PermissionError:
                if retry==24:raise
                time.sleep(.08)
def read(path):
    with fileguard:
        return json.loads(path.read_text(encoding='utf8'))
def config(folder,slot):
    cfg=copy.deepcopy(load_config())
    p=cfg['paths']
    p.update(source_root=folder/'Documents',data_dir=folder/'data',model_dir=RUNTIME/'models/embed')
    cfg['service']['reranker_dir']=str(RUNTIME/'models/rerank')
    prefix=cfg['milvus']['collection']
    if not re.fullmatch('ti_demo',prefix) or slot not in ('a','b'):raise ValueError('非法索引配置')
    cfg['milvus']['collection']=prefix+'_'+slot
    return cfg
def inventory(folder):
    con=sqlite3.connect((folder/'data/state.sqlite3').as_uri()+'?mode=ro',uri=True)
    con.row_factory=sqlite3.Row
    try:return {r['doc_id']:dict(r) for r in con.execute("select doc_id,title,rel_path,kind,size,pages,sha256,status,error,category from assets where status!='removed'")}
    finally:con.close()
def chunks(folder):
    with (folder/'data/chunks.jsonl').open(encoding='utf8') as f:return [json.loads(l) for l in f]
def remote(db,coll):
    it=db.query_iterator(collection_name=coll,batch_size=300,output_fields=['chunk_id','doc_id','document','page','page_label','title','section','category','source','chunk_idx','kind','vector'],filter='',consistency_level='Strong')
    rows={}
    try:
        while batch:=it.next():
            for r in batch:rows[r['chunk_id']]=r
    finally:it.close()
    return rows
def sync(cfg,folder,progress):
    from pymilvus import MilvusClient
    m=cfg['milvus']
    coll=m['collection']
    if HEAD.exists() and coll.endswith('_'+read(HEAD)['slot']) and folder.name!=read(HEAD)['version']:raise RuntimeError('禁止覆盖在线集合')
    cs=chunks(folder)
    vec=np.load(folder/'data/vectors.npy',allow_pickle=False)
    if vec.shape!=(len(cs),512) or not np.isfinite(vec).all():raise ValueError('向量文件异常')
    ids={r['chunk_id'] for r in cs}
    if not ids or len(ids)!=len(cs):raise ValueError('空清单或重复分块')
    db=MilvusClient(uri=m['uri'],timeout=60)
    try:
        ensure_collection(db,coll)
        db.load_collection(coll)
        before=remote(db,coll)
        def matches(row,other):
            return other is not None and all(row[k]==other[k] for k in row if k!='vector') and np.allclose(row['vector'],other['vector'],atol=1e-6)
        records=[_milvus_row(c,v.tolist()) for c,v in zip(cs,vec)]
        changes=[r for r in records if not matches(r,before.get(r['chunk_id']))]
        stale=list(before.keys()-ids)
        for i in range(0,len(changes),200):
            db.upsert(collection_name=coll,data=changes[i:i+200])
            if i%1000==0:progress(70+int(12*i/len(changes)),'同步备用索引')
        for i in range(0,len(stale),500):db.delete(collection_name=coll,ids=stale[i:i+500])
        if changes or stale:db.flush(coll)
        progress(84,'核对向量、正文与引用')
        after=remote(db,coll) if changes or stale else before
        if ids!=after.keys() or any(not matches(r,after.get(r['chunk_id'])) for r in records):raise ValueError('Milvus 对账失败')
        return {'synced':len(changes),'stale':len(stale)}
    finally:db.close()
def check(folder):
    docs=inventory(folder)
    ids={c['doc_id'] for c in chunks(folder)}
    if not ids or ids!=docs.keys():raise ValueError('源文档、分块清单不一致')
    for d in docs.values():
        p=folder/'Documents'/d['rel_path']
        if not p.resolve().is_relative_to((folder/'Documents').resolve()) or sha256_file(p)!=d['sha256']:raise ValueError('原件校验失败 '+d['rel_path'])
def ledger(folder):
    import collections
    groups=collections.defaultdict(list)
    for c in chunks(folder):groups[c['doc_id']].append(c)
    con=sqlite3.connect(folder/'data/state.sqlite3')
    with con:
        con.execute('delete from indexed')
        for k,g in groups.items():
            h=hashlib.sha256(json.dumps(g,sort_keys=True).encode()).hexdigest()
            con.execute('insert into indexed values(?,?,?,?)',(k,len(g),h,time.strftime('%F %T') if os.name!='nt' else time.strftime('%Y-%m-%d %H:%M:%S')))
            con.execute('update assets set abs_path=? where doc_id=?',(str(folder/'Documents'/g[0]['source']),k))
    con.close()
def activate(state,folder,slot,progress):
    cfg=config(folder,slot)
    check(folder)
    if not HEAD.exists() or folder.name!=read(HEAD)["version"]:ledger(folder)
    result=sync(cfg,folder,progress)
    progress(93,'加载检索与业务目录')
    engine=Engine(cfg,shared=state.get('engine'))
    business=Business(engine)
    docs=list(inventory(folder).values())
    for d in docs:d['chunks']=len(engine.by_doc[d['doc_id']])
    meta={'version':folder.name,'slot':slot}
    save(HEAD,meta)
    state.update(engine=engine,business=business,items=docs,**meta)
    return result
def boot(state):
    for p in JOBS.glob('*.json'):
        task=read(p)
        if task['status']=='running':
            task.update(status='interrupted',message='服务中断，请检查当前版本后重试')
            save(p,task)
    if HEAD.exists():
        meta=read(HEAD)
        activate(state,VERS/meta['version'],meta['slot'],lambda *_:None)
        return
    # A clean install has neither cached embeddings nor a published version.
    dest=VERS/('demo-'+stamp())
    src=ROOT.parent/'examples'/'documents'
    docs=[(p.relative_to(src).as_posix(),p.read_bytes(),None)
          for p in sorted(src.rglob('*')) if p.is_file() and not p.name.startswith(('~$', '.'))]
    if not docs:
        raise RuntimeError('缺少 examples/documents 演示资料')
    def report(percent,message):
        print(f'{percent}% {message}',flush=True)
    build(None,dest,config(dest,'a'),docs,report)
    activate(state,dest,'a',report)

def archive(folder,key):
    path=BACK/(key+'.zip')
    tmp=path.with_suffix('.partial')
    with zipfile.ZipFile(tmp,'w',compression=zipfile.ZIP_DEFLATED,compresslevel=1) as z:
        for p in folder.rglob('*'):
            if p.is_file():z.write(p,p.relative_to(folder).as_posix(),compress_type=zipfile.ZIP_STORED if p.suffix in ('.pdf','.docx','.npy') else zipfile.ZIP_DEFLATED)
    with zipfile.ZipFile(tmp) as z:
        if z.testzip():raise ValueError('备份自检失败')
    os.replace(tmp,path)
    save(path.with_suffix('.json'),dict(id=key,version=folder.name,size=path.stat().st_size,hash=sha256_file(path)))
def unpack(key,dest):
    if not re.fullmatch(r'\d{8}-\d{6}-[0-9a-f]{8}',key):raise ValueError('无效备份编号')
    p=BACK/(key+'.zip')
    if sha256_file(p)!=read(p.with_suffix('.json'))['hash']:raise ValueError('备份校验失败')
    with zipfile.ZipFile(p) as z:
        for name in z.namelist():
            if not (dest/name).resolve().is_relative_to(dest.resolve()) or ':' in name:raise ValueError('备份路径异常')
        z.extractall(dest)
def build(old,dest,cfg,changes,progress):
    import gc
    # All originals are immutable. Updates replace the path, never write a linked file in place.
    expected=set()
    if old is not None:
        shutil.copytree(old/'Documents',dest/'Documents',copy_function=os.link)
        shutil.copytree(old/'data',dest/'data')
        expected=set(inventory(old))
    for rel,blob,did in changes:
        p=dest/'Documents'/rel
        if not p.resolve().is_relative_to((dest/'Documents').resolve()):raise ValueError('路径异常')
        if blob is None:
            p.unlink()
            expected.remove(did)
            for name in ('cleaned','extracted'):(dest/'data'/name/(did+'.json')).unlink(missing_ok=True)
        else:
            p.parent.mkdir(parents=True,exist_ok=True)
            if not did and p.exists():raise ValueError('文件已存在，请使用更新')
            tmp=p.with_name(uuid.uuid4().hex+'.tmp')
            tmp.write_bytes(blob)
            os.replace(tmp,p)

            expected.add(hashlib.sha1(rel.encode('utf8')).hexdigest()[:12])
    progress(15,'扫描文件与重复内容')
    scan(cfg)
    inv=inventory(dest)
    if set(inv)!=expected:raise ValueError('检测到计划外的文件变动')
    if any(x['status'] in ('duplicate','empty') for x in inv.values()):raise ValueError('发现相同内容或空文件，已取消整批操作')
    progress(24,'解析文档、表格与 OCR')
    run_extract(cfg,workers=1)
    progress(39,'清洗与质量检查')
    run_clean(cfg)
    for d in inventory(dest).values():
        if d['status'] not in ('cleaned','chunked'):raise ValueError(d['rel_path']+' 未通过入库检查：'+str(d['error'] or d['status'])[:160])
    progress(47,'增量生成分块和章节')
    run_chunk(cfg,incremental=old is not None)
    for d in inventory(dest).values():
        if d['status']!='chunked':raise ValueError(d['rel_path']+' 未通过入库检查：'+str(d['error'] or d['status'])[:160])
    if {c['doc_id'] for c in chunks(dest)}!=expected:raise ValueError('分块与目标文档不一致')
    progress(57,'复用已有向量')
    prev=chunks(old) if old else []
    vec=np.load(old/'data/vectors.npy',allow_pickle=False) if old else []
    index={x['document']:v for x,v in zip(prev,vec,strict=True)}
    cs=chunks(dest)
    new=list(dict.fromkeys(x['document'] for x in cs if x['document'] not in index))
    if new:
        enc=Encoder(cfg)
        for i in range(0,len(new),64):
            progress(58+int(10*i/len(new)),f'增量编码 {i}/{len(new)}')
            batch=new[i:i+64]
            index.update(zip(batch,enc.encode(batch),strict=True))
        del enc
        gc.collect()
    np.save(dest/'data/vectors.npy',np.array([index[x['document']] for x in cs],dtype='float32'))
    return len(new)
def dispatch(state,action,changes=(),backup='',version=''):
    if not gate.acquire(False):raise ValueError('已有任务执行中')
    key=stamp()
    job=dict(id=key,action=action,status='running',percent=1,message='准备任务',files=[x[0] for x in changes],previous=state['version'])
    def update(p,msg):
        job.update(percent=p,message=msg)
        save(JOBS/(key+'.json'),job)
    def worker():
        try:
            old=VERS/state['version']
            if action=='backup':
                update(15,'正在打包原件、分块、账本和向量')
                archive(old,key)
            else:
                dest=VERS/key
                dest.mkdir()
                slot='b' if state['slot']=='a' else 'a'
                update(5,'创建独立版本')
                if action=='restore':unpack(backup,dest)
                else:job['encoded']=build(old,dest,config(dest,slot),changes,update)
                job.update(activate(state,dest,slot,update))
                job['version']=key
            job['status']='done'
            update(100,'备份已校验' if action=='backup' else '已发布并刷新检索')
        except (Exception,SystemExit) as exc:
            import traceback
            traceback.print_exc()
            job['status']='failed'
            update(job['percent'],str(exc)[:260] or '任务失败')
        finally:gate.release()
    try:
        if version!=state['version']:raise ValueError('版本已变化，请刷新后重试')
        update(1,'任务已创建')
        threading.Thread(target=worker,daemon=False).start()
        return key
    except BaseException:
        gate.release()
        raise

