"""管理文档版本、增量向量编码和 Milvus 双集合轮换发布。"""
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
# 先写临时文件再替换目标，避免管理页读到尚未写完的版本指针或任务记录。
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
# 每次复制配置并绑定本次版本目录和集合，防止修改在线引擎使用的路径。
def config(folder,slot):
    cfg=copy.deepcopy(load_config())
    p=cfg['paths']
    p.update(source_root=folder/'Documents',data_dir=folder/'data',model_dir=RUNTIME/'models/embed')
    cfg['service']['reranker_dir']=str(RUNTIME/'models/rerank')
    prefix=cfg['milvus']['collection']
    if not re.fullmatch('ti_demo',prefix) or slot not in ('a','b'):raise ValueError('非法索引配置')
    cfg['milvus']['collection']=prefix+'_'+slot
    return cfg
# 只读查询版本内的 SQLite 台账，已移除记录不计入当前文档。
def inventory(folder):
    con=sqlite3.connect((folder/'data/state.sqlite3').as_uri()+'?mode=ro',uri=True)
    con.row_factory=sqlite3.Row
    try:return {r['doc_id']:dict(r) for r in con.execute("select doc_id,title,rel_path,kind,size,pages,sha256,status,error,category from assets where status!='removed'")}
    finally:con.close()
def chunks(folder):
    with (folder/'data/chunks.jsonl').open(encoding='utf8') as f:return [json.loads(l) for l in f]
# 分批读取目标集合的正文、引用和向量，按分块编号建立对账表。
def remote(db,coll):
    it=db.query_iterator(collection_name=coll,batch_size=300,output_fields=['chunk_id','doc_id','document','page','page_label','title','section','category','source','chunk_idx','kind','vector'],filter='',consistency_level='Strong')
    rows={}
    try:
        while batch:=it.next():
            for r in batch:rows[r['chunk_id']]=r
    finally:it.close()
    return rows
# 以本地分块和向量为准，补写变化的记录、移除过期记录，再回读核对。
def sync(cfg,folder,progress):
    from pymilvus import MilvusClient
    m=cfg['milvus']
    coll=m['collection']
    if HEAD.exists() and coll.endswith('_'+read(HEAD)['slot']) and folder.name!=read(HEAD)['version']:raise RuntimeError('禁止覆盖在线集合')
    cs=chunks(folder)
    vec=np.load(folder/'data/vectors.npy',allow_pickle=False)
    if vec.shape!=(len(cs),512) or not np.isfinite(vec).all():raise ValueError('向量文件异常')
    ids={r['chunk_id'] for r in cs}
    if (not ids and not folder.name.startswith('initial-')) or len(ids)!=len(cs):raise ValueError('空清单或重复分块')
    db=MilvusClient(uri=m['uri'],timeout=60)
    try:
        ensure_collection(db,coll)
        db.load_collection(coll)
        before=remote(db,coll)
        if not cs and before:
            raise RuntimeError('Milvus 已有记录，禁止空库覆盖，请核对数据卷与本地版本')
        # 向量允许浮点舍入误差，正文和引用字段必须逐项相同。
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
# 发布前核对文档、分块归属和原件哈希，防止引用指向错误版本。
def check(folder):
    docs=inventory(folder)
    ids={c['doc_id'] for c in chunks(folder)}
    if (not ids and not folder.name.startswith('initial-')) or ids!=docs.keys():raise ValueError('源文档、分块清单不一致')
    for d in docs.values():
        p=folder/'Documents'/d['rel_path']
        if not p.resolve().is_relative_to((folder/'Documents').resolve()) or sha256_file(p)!=d['sha256']:raise ValueError('原件校验失败 '+d['rel_path'])
# 根据最终分块重建索引台账，并将原件路径改为当前版本的实际位置。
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
# 校验和加载新引擎成功后才切换活动版本，失败时原引擎继续处理查询。
def activate(state,folder,slot,progress):
    cfg=config(folder,slot)
    check(folder)
    if not HEAD.exists() or folder.name!=read(HEAD)["version"]:ledger(folder)
    cfg['allow_empty']=folder.name.startswith('initial-')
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
# 启动时标记未完成的手动任务，再按活动指针恢复知识库。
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
    # 首次启动只初始化空台账。若已有版本却丢失指针，禁止以空库覆盖原有数据。
    if any(VERS.glob('*/data/state.sqlite3')):
        raise RuntimeError('发现已有知识库但缺少 active.json，请先恢复活动版本指针')
    dest=VERS/('initial-'+stamp())
    (dest/'Documents').mkdir(parents=True)
    cfg=config(dest,'a')
    scan(cfg)
    for name in ('chunks.jsonl','sections.jsonl'):
        (dest/'data'/name).touch()
    np.save(dest/'data/vectors.npy',np.empty((0,512),dtype='float32'))
    activate(state,dest,'a',lambda *_:None)

# 打包单个版本并校验压缩包，另外保存摘要以便恢复时核对。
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
# 恢复前检查备份摘要和所有成员路径，避免解压到目标目录之外。
def unpack(key,dest):
    if not re.fullmatch(r'\d{8}-\d{6}-[0-9a-f]{8}',key):raise ValueError('无效备份编号')
    p=BACK/(key+'.zip')
    if sha256_file(p)!=read(p.with_suffix('.json'))['hash']:raise ValueError('备份校验失败')
    with zipfile.ZipFile(p) as z:
        for name in z.namelist():
            if not (dest/name).resolve().is_relative_to(dest.resolve()) or ':' in name:raise ValueError('备份路径异常')
        z.extractall(dest)
# 在候选目录应用手动变更。整批解析和切块通过后才进入向量编码。
def build(old,dest,cfg,changes,progress):
    # 不同版本用硬链接共享原件。更新时替换目录项，原地写入会同时修改历史版本。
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
    return encode_increment(old,dest,cfg,progress)


# 以送入编码器的完整文本为键复用旧向量，按新分块顺序写回，保持行号对应。
def encode_increment(old,dest,cfg,progress):
    import gc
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
# 与文件夹同步共用写锁。接到过期版本的请求时拒绝执行，避免覆盖刚发布的变更。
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
                if not state['items']:raise ValueError('空知识库无需备份，请先入库')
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
