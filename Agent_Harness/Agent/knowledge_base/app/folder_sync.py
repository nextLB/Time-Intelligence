"""文件夹同步使用持久化队列，写任务串行执行，每轮最多发布一个版本。"""
import hashlib
import json
import logging
import os
import shutil
import sqlite3
import threading
import time
import uuid
from collections import Counter
from contextlib import closing
from pathlib import Path

import manager as m
from ingest.scan import KIND_BY_EXT, sha256_file

from kb_paths import SYNC as BASE, BASE as STORAGE, DOCUMENTS
BASE.mkdir(exist_ok=True)
POLL = 5
BATCH = 50
MAX_MIB = m.load_config().get('folder_sync', {}).get('max_file_mib', 512)
if type(MAX_MIB) is not int or MAX_MIB <= 0:
    raise ValueError('folder_sync.max_file_mib 必须为正整数')
LIMIT = MAX_MIB * 1024**2


# 只对短暂的读写、锁定、连接或数据库可用性问题进行退避重试。
def transient(exc):
    if isinstance(exc, (TimeoutError, ConnectionError, FileNotFoundError, PermissionError)):
        return True
    if isinstance(exc, OSError):
        import errno
        return exc.errno in (errno.EAGAIN, errno.EBUSY, errno.EIO, errno.ETIMEDOUT) or getattr(exc,'winerror',0) in (32,33)
    if isinstance(exc, sqlite3.OperationalError):
        return any(t in str(exc).lower() for t in ('locked','busy','disk i/o'))
    return type(exc).__module__.startswith(('pymilvus','grpc')) and any(
        x in str(exc).lower() for x in ('timeout','unavailable','connect','deadline','temporarily'))


class ChangedDuringRead(OSError):
    pass

LIVE = ('queued','running','paused','publishing','retrying')
stop = threading.Event()
lock = threading.RLock()
log = logging.getLogger('rag.sync')


# 同步队列独立于知识库版本，切换集合或恢复备份不会回滚任务状态。
def db():
    c = sqlite3.connect(BASE/'queue.sqlite3', timeout=15, isolation_level=None)
    c.row_factory = sqlite3.Row
    return c


with closing(db()) as c:
    c.executescript("""
    CREATE TABLE IF NOT EXISTS sources(
      id TEXT PRIMARY KEY, name TEXT COLLATE NOCASE UNIQUE, path TEXT COLLATE NOCASE UNIQUE,
      auto INTEGER, seconds INTEGER, stable INTEGER, watch INTEGER,
      signature TEXT DEFAULT '', due REAL DEFAULT 0, error TEXT DEFAULT '');
    CREATE TABLE IF NOT EXISTS jobs(
      id TEXT PRIMARY KEY, source TEXT, mode TEXT, status TEXT, message TEXT DEFAULT '',
      percent INTEGER DEFAULT 0, attempts INTEGER DEFAULT 0, due REAL DEFAULT 0,
      version TEXT DEFAULT '', encoded INTEGER DEFAULT 0, report TEXT DEFAULT '[]');
    CREATE TABLE IF NOT EXISTS ignored(
      source TEXT, path TEXT, digest TEXT, status TEXT, detail TEXT, PRIMARY KEY(source,path));
    CREATE TABLE IF NOT EXISTS observations(
      source TEXT, path TEXT, sig TEXT, since REAL, PRIMARY KEY(source,path));
    """)


def execute(sql,*args):
    with closing(db()) as c:
        return c.execute(sql,args).rowcount


def rows(sql,*args):
    with closing(db()) as c:
        return [dict(r) for r in c.execute(sql,args)]


def one(table,key):
    data=rows('SELECT * FROM '+table+' WHERE id=?',key)
    if not data:
        raise ValueError('记录不存在')
    return data[0]


# 只接受服务所在电脑上的独立资料目录，避免把项目和运行产物再次导入。
def root_path(raw):
    path=Path(raw)
    if not path.is_absolute() or str(path).startswith(('\\\\','//')):
        raise ValueError('请指定本机绝对目录路径')
    path=path.resolve(strict=True)
    project=m.ROOT.parent
    # 允许监控原始资料，禁止扫描模型、版本、数据库及其父目录。
    if STORAGE.is_relative_to(path) or (path.is_relative_to(STORAGE) and not path.is_relative_to(DOCUMENTS)):
        raise ValueError('RAG 存储目录内仅允许同步 Documents 及其子目录')
    if (not path.is_dir() or path==Path(path.anchor) or path==Path.home()
            or project.is_relative_to(path) or path.is_relative_to(project)):
        raise ValueError('请选择项目外独立的资料目录，不能使用磁盘根目录或用户主目录')
    return path


def active(sid):
    return any(j['status'] in LIVE for j in rows('SELECT status FROM jobs WHERE source=? ORDER BY rowid DESC LIMIT 1',sid))


# 检查名称和父子目录冲突。新来源默认关闭自动同步，等用户确认后再启用。
def source(data):
    from admin import part
    name=part(data['name'].strip())
    if len(name)>40:
        raise ValueError('名称最多 40 字')
    path=root_path(data['path'].strip())
    with lock:
        for s in rows('SELECT * FROM sources'):
            other=Path(s['path'])
            if path.is_relative_to(other) or other.is_relative_to(path) or name.casefold()==s['name'].casefold():
                raise ValueError('名称重复或与已有数据源目录重叠')
        sid=uuid.uuid4().hex[:12]
        execute('INSERT INTO sources(id,name,path,seconds,stable,auto,watch) VALUES(?,?,?,?,?,?,?)',
                sid,name,str(path),600,30,0,1)
        return sid


# 检查和入队共用同一把锁，防止定时扫描与手动操作为同一来源重复排队。
def queue(sid,mode):
    with lock:
        one('sources',sid)
        if active(sid):
            raise ValueError('该数据源已有未结束任务')
        key=m.stamp()
        execute("INSERT INTO jobs(id,source,mode,status) VALUES(?,?,?,'queued')",key,sid,mode)
        return key


# 统一处理来源配置和任务状态转换。进入发布阶段后不再接受暂停或取消。
def action(op,data):
    sid=data.get('id','')
    with lock:
        if op=='add':
            return source(data)
        if op in ('scan','run','retry'):
            if op=='retry' and not failed_paths(sid):
                raise ValueError('没有可重试的失败文件')
            return queue(sid,op)
        if op in ('pause','resume','cancel'):
            before,after={'pause':(('queued','running','retrying'),'paused'),
                          'resume':(('paused',),'queued'),'cancel':(('queued','paused','running','retrying'),'cancelled')}[op]
            if one('jobs',sid)['status'] not in before:
                raise ValueError('任务状态已变化或已进入原子发布阶段')
            execute('UPDATE jobs SET status=?,due=0,message=? WHERE id=?',after,op,sid)
            if op=='cancel' and not m.gate.locked():
                shutil.rmtree(BASE/sid,ignore_errors=True)
            return sid
        one('sources',sid)
        if op=='remove':
            if active(sid):
                raise ValueError('请先取消同步任务')
            execute('DELETE FROM ignored WHERE source=?',sid)
            execute('DELETE FROM observations WHERE source=?',sid)
            execute('DELETE FROM sources WHERE id=?',sid)
        elif op=='settings':
            interval=int(data['seconds'])
            stable=int(data['stable'])
            if not 10<=interval<=86400 or not 1<=stable<=3600:
                raise ValueError('全量扫描间隔 10–86400 秒，稳定时间 1–3600 秒')
            execute('UPDATE sources SET auto=?,watch=?,seconds=?,stable=?,due=0 WHERE id=?',
                    int(data.get('auto') is True),int(data.get('watch') is True),interval,stable,sid)
        else:
            raise ValueError('未知操作')
        return sid


# 重试只针对最近一次实际处理的失败项，不把扫描预览当作发布记录。
def failed_paths(sid):
    for j in rows("SELECT report FROM jobs WHERE source=? AND mode!='scan' AND status IN ('done','partial','failed') ORDER BY rowid DESC LIMIT 1",sid):
        return {r['path'] for r in json.loads(j['report']) if r['status']=='failed'}
    return set()


def summary():
    jobs=rows('''SELECT id,source,mode,status,message,percent,attempts,version,encoded,
        length(report) AS size FROM jobs ORDER BY status IN ('queued','running','paused','publishing','retrying') DESC,rowid DESC LIMIT 40''')
    return dict(max_file_mib=MAX_MIB,sources=rows('SELECT * FROM sources ORDER BY name'),jobs=jobs)


# 递归收集支持的文件，用大小和纳秒修改时间生成轻量指纹，跳过链接和临时文件。
def walk(root, key=None):
    def raise_error(e):
        raise e
    def allowed(p):
        return (not p.name.startswith(('.', '~$')) and not p.is_symlink()
                and not p.is_junction() and p.name.lower() not in ('thumbs.db','desktop.ini'))
    result={}
    for path,dirs,files in os.walk(root,onerror=raise_error):
        if key:
            checkpoint(key)
        parent=Path(path)
        dirs[:]=sorted(n for n in dirs if allowed(parent/n))
        for name in sorted(files):
            f=parent/name
            if f.suffix.lower() not in KIND_BY_EXT or not allowed(f):
                continue
            try:
                st=f.stat()
                result[f.relative_to(root).as_posix()]=f'{st.st_size}/{st.st_mtime_ns}'
            except OSError:
                result[f.relative_to(root).as_posix()]='unreadable'
    return result


# 对排序后的目录清单计算摘要，避免目录枚举顺序变化触发无效同步。
def signature(files):
    return hashlib.sha256(json.dumps(files,sort_keys=True).encode()).hexdigest()


# 文件指纹变化时重新计时，连续稳定满指定秒数后才由自动任务处理。
def observe(s,files):
    now=time.time()
    with closing(db()) as c:
        c.execute('BEGIN')
        known={r['path']:r for r in c.execute('SELECT * FROM observations WHERE source=?',(s['id'],))}
        waits={}
        for path,sig in files.items():
            prev=known.get(path)
            if prev and prev['sig']==sig:
                since=prev['since']
            else:
                since=now
                c.execute('INSERT OR REPLACE INTO observations VALUES(?,?,?,?)',(s['id'],path,sig,now))
            if since+s['stable']>now:
                waits[path]=since+s['stable']
        c.executemany('DELETE FROM observations WHERE source=? AND path=?',[(s['id'],p) for p in known.keys()-files.keys()])
        c.commit()
    return waits


class Interrupted(Exception):
    pass


# 在目录或文件边界检查暂停、取消和停机信号，避免打断版本切换。
def checkpoint(key):
    if stop.is_set() or rows('SELECT status FROM jobs WHERE id=?',key)[0]['status']!='running':
        raise Interrupted()


def prepare(stage,rel,source,digest):
    """保存通过校验的单文件解析结果，供暂停后继续或重启恢复时复用。"""
    marker=stage/'ready.json'
    if marker.exists() and m.read(marker)==[rel,digest]:
        return
    if stage.exists():
        shutil.rmtree(stage)
    target=stage/'Documents'/rel
    target.parent.mkdir(parents=True)
    # 分段拷贝并复核内容，文件仍在写入时不能发布不完整副本。
    h=hashlib.sha256()
    with source.open('rb') as src, target.open('wb') as dst:
        for block in iter(lambda: src.read(1024*1024), b''):
            if dst.tell()+len(block)>LIMIT:
                raise ChangedDuringRead('文件大小发生变化')
            h.update(block)
            dst.write(block)
    if h.hexdigest()!=digest:
        raise ChangedDuringRead('读取期间内容发生变化')
    cfg=m.config(stage,'a')
    m.scan(cfg)
    m.run_extract(cfg,workers=1)
    m.run_clean(cfg)
    m.run_chunk(cfg)
    doc=next(iter(m.inventory(stage).values()))
    if doc['status']!='chunked' or not m.chunks(stage):
        reason=doc['error'] or '正文不足或无法切块'
        # 解析子任务通过台账传递异常，保留可恢复的读写故障类型。
        if reason.startswith(('PermissionError:', 'TimeoutError:', 'FileNotFoundError:', 'ConnectionError:')):
            raise ChangedDuringRead(reason)
        raise ValueError(reason)
    m.save(marker,[rel,digest])


def publish(state,key,accepted):
    """只合并处理成功的文件。更新失败时保留该文档的旧内容。"""
    old=m.VERS/state['version']
    dest=m.VERS/key
    if dest.exists():
        if key==state['version']:
            raise RuntimeError('不能覆盖在线版本')
        dest.rename(m.VERS/('incomplete-'+m.stamp()))
    slot='b' if state['slot']=='a' else 'a'
    cfg=m.config(dest,slot)
    shutil.copytree(old/'Documents',dest/'Documents',copy_function=os.link)
    shutil.copytree(old/'data',dest/'data')
    changed=set()
    metadata=[]
    for rel,stage,previous in accepted:
        if previous and previous!=rel:
            (dest/'Documents'/previous).unlink()
            oldid=hashlib.sha1(previous.encode()).hexdigest()[:12]
            changed.add(oldid)
            for sub in ('cleaned','extracted'):
                (dest/'data'/sub/(oldid+'.json')).unlink(missing_ok=True)
        target=dest/'Documents'/rel
        target.parent.mkdir(parents=True,exist_ok=True)
        target.unlink(missing_ok=True)
        os.link(stage/'Documents'/rel,target)
        with closing(sqlite3.connect(stage/'data/state.sqlite3')) as c:
            row=c.execute('SELECT title,category,pages,metrics,kind,doc_id FROM assets').fetchone()
        changed.add(row[-1])
        metadata.append(row)
        for sub in ('cleaned','extracted'):
            f=Path('data')/sub/(row[-1]+'.json')
            shutil.copyfile(stage/f,dest/f)
    m.scan(cfg)
    if any(r['status'] in ('empty','duplicate') for r in m.inventory(dest).values()):
        raise ValueError('候选版本存在空文件或重复内容，保留上一版本')
    with closing(sqlite3.connect(dest/'data/state.sqlite3')) as c:
        c.executemany("UPDATE assets SET title=?,category=?,pages=?,metrics=?,kind=?,status='chunked',error=NULL WHERE doc_id=?",metadata)
        c.commit()
    for name in ('chunks.jsonl','sections.jsonl'):
        with (dest/'data'/name).open('w',encoding='utf8') as out:
            with (old/'data'/name).open(encoding='utf8') as src:
                for line in src:
                    if json.loads(line)['doc_id'] not in changed:
                        out.write(line)
            for _,stage,_ in accepted:
                with (stage/'data'/name).open(encoding='utf8') as src:
                    shutil.copyfileobj(src,out)
    reports=dest/'data'/'reports'
    # 移除从旧版本复制的阶段统计，避免把旧计数当成本次同步结果。
    for name in ('clean.json','chunk.json','extract.json'):
        (reports/name).unlink(missing_ok=True)
    m.save(reports/'sync.json',dict(task=key,changed=len(accepted),chunks=len(m.chunks(dest))))
    def progress(percent,msg):
        execute('UPDATE jobs SET percent=?,message=? WHERE id=?',80+int(percent*.19),msg,key)
    encoded=m.encode_increment(old,dest,cfg,progress)
    m.activate(state,dest,slot,progress)
    return encoded



# 对照在线文档判断新增、更新、重复和移动。预览不发布，正式同步隔离单个文件的错误。
def run(state,job):
    from admin import valid,part
    key,sid,mode=job['id'],job['source'],job['mode']
    s=one('sources',sid)
    root=root_path(s['path'])
    if root!=Path(s['path']):
        raise ValueError('数据源目录已重定向，请重新登记')
    prefix='同步/'+s['name']+'/'
    files=walk(root,key)
    waits=observe(s,files) if mode=='auto' else {}
    cached={r['path']:r for r in rows('SELECT * FROM ignored WHERE source=?',sid)}
    retry=failed_paths(sid) if mode=='retry' else None
    docs={r['rel_path']:r['sha256'] for r in state['items']}
    owners={h:r for r,h in docs.items()}
    folded={r.casefold():r for r in docs}
    previous={r for r in docs if r.startswith(prefix)}
    missing=previous-{prefix+path for path in files}
    report=[]
    accepted=[]
    def update(index):
        execute('UPDATE jobs SET report=?,percent=?,message=? WHERE id=?',
            json.dumps(report,ensure_ascii=False),int(index*79/max(1,len(files))),
            f'已检查 {index} / {len(files)}，待发布 {len(accepted)}',key)
    from itertools import islice
    # 按批读取清单并定期保存报告。文件逐个解析，避免同时把整批原文放进内存。
    def batches():
        pending=iter(files.items())
        while batch:=list(islice(pending,BATCH)):
            yield from batch
    for i,(path,sig) in enumerate(batches()):
        checkpoint(key)
        if i%BATCH==0:
            update(i)
        elif i%5==0:
            execute('UPDATE jobs SET percent=?,message=? WHERE id=?',int(i*79/len(files)),
                    f'第 {1+i//BATCH} 批 · {i}/{len(files)} · {path}',key)
        if retry is not None and path not in retry:
            continue
        rel=prefix+path
        row=dict(path=path,status='failed',detail='')
        report.append(row)
        if path in waits:
            row.update(status='waiting',detail='等待文件稳定')
            continue
        digest=None
        try:
            f=root/path
            if not f.resolve(strict=True).is_relative_to(root) or f.is_symlink():
                raise ValueError('路径超出数据源')
            for segment in Path(path).parts:
                part(segment)
            size=f.stat().st_size
            if size==0:
                row.update(status='skipped',detail='空文件，等待补充内容')
                continue
            if len(rel)>145:
                row.update(status='pending',detail='入库相对路径超过 145 字，请缩短路径')
                continue
            if size>LIMIT:
                row.update(status='pending',detail=f'文件 {size/1024**2:.2f} MiB 超过本地上限 {MAX_MIB} MiB')
                continue
            digest=sha256_file(f)
            row['sha256']=digest
            if docs.get(rel)==digest:
                row['status']='unchanged'
                continue
            owner=owners.get(digest)
            moved=owner in missing and rel not in docs and Path(owner).suffix.lower()==f.suffix.lower()
            if owner and not moved:
                row.update(status='duplicate',detail=owner)
                continue
            if folded.get(rel.casefold()) not in (None,rel,owner):
                raise ValueError('目标路径大小写冲突')
            # 定时扫描仍检查内容哈希，文件补全后即使名称未变也能重新入库。
            prev=cached.get(path)
            if prev and prev['digest']==digest and mode in ('scan','auto'):
                row.update(status=prev['status'],detail=prev['detail'])
                continue
            with f.open('rb') as stream:
                header=stream.read(16)
            st=f.stat()
            if sig!=f'{st.st_size}/{st.st_mtime_ns}':
                raise ChangedDuringRead('读取期间文件发生变化')
            valid(f.name,header,source=f)
            status='moved' if moved else 'updated' if rel in docs else 'added'
            if mode!='scan':
                stage=BASE/key/hashlib.sha1(rel.encode()).hexdigest()[:12]
                prepare(stage,rel,f,digest)
                if prev:
                    execute('DELETE FROM ignored WHERE source=? AND path=?',sid,path)
                accepted.append((rel,stage,owner if moved else None))
            row.update(status=status,detail=owner or '')
            if moved:
                missing.remove(owner)
            owners[digest]=rel
            folded[rel.casefold()]=rel
        except (Exception,SystemExit) as exc:
            reason=str(exc)[:300]
            if isinstance(exc,ChangedDuringRead) or transient(exc):
                row.update(status='failed',detail=reason)
            elif reason=='placeholder':
                row.update(status='skipped',detail='占位说明，等待补充正文')
            else:
                row.update(status='pending',detail=reason or '文件无法解析，请检查内容')
            if mode!='scan' and digest and row['status']!='failed':
                execute('INSERT OR REPLACE INTO ignored VALUES(?,?,?,?,?)',
                        sid,path,digest,row['status'],row['detail'])
    if retry is None:
        report.extend(dict(path=r[len(prefix):],status='missing',detail='保留库内资料，请人工核对') for r in sorted(missing))
    update(len(files))
    counts=Counter(r['status'] for r in report)
    with lock:
        checkpoint(key)
        execute("UPDATE jobs SET status='publishing',percent=80,message='汇总与校验' WHERE id=?",key)
    encoded=0
    if accepted:
        encoded=publish(state,key,accepted)
    result='partial' if counts['failed'] else 'done'
    message=f"跳过 {counts['skipped']}，待处理 {counts['pending']}，失败 {counts['failed']}，重复 {counts['duplicate']}，缺失 {counts['missing']}"
    if mode=='scan':
        message='仅预览，未发布。'+message
    else:
        message=f'已发布 {len(accepted)} 份。'+message
    if mode=='auto':
        due=min([time.time()+s['seconds'],*waits.values()])
        execute("UPDATE sources SET signature=?,due=?,error='' WHERE id=?",signature(files),due,sid)
    execute('UPDATE jobs SET status=?,percent=100,message=?,version=?,encoded=? WHERE id=?',
            result,message,state['version'],encoded,key)
    if result=='partial' and mode in ('run','auto','retry') and job['attempts']<3:
        with lock:
            if not active(sid) and rows('SELECT id FROM sources WHERE id=?',sid):
                retrykey=queue(sid,'retry')
                execute("UPDATE jobs SET status='retrying',attempts=?,due=?,message='等待自动重试' WHERE id=?",
                    job['attempts']+1,time.time()+10*2**job['attempts'],retrykey)


# 轻量轮询负责发现变化，定时全量扫描补查大小和修改时间均未改变的内容。
def schedule():
    for s in rows('SELECT * FROM sources WHERE auto=1'):
        if active(s['id']) or (s['error'] and s['due']>time.time()):
            continue
        try:
            due=s['due']<=time.time()
            if due or (s['watch'] and signature(walk(root_path(s['path'])))!=s['signature']):
                with lock:
                    if one('sources',s['id'])['auto'] and not active(s['id']):
                        queue(s['id'],'auto')
        except (OSError,ValueError) as exc:
            execute('UPDATE sources SET error=?,due=? WHERE id=?',str(exc)[:240],time.time()+30,s['id'])


# 重启时核对已发布的版本号，恢复中断任务。写锁被占用时让任务继续排队。
def worker(state):
    execute("UPDATE jobs SET status='done',percent=100,version=id,message='已恢复发布' WHERE status='publishing' AND id=?",state['version'])
    execute("UPDATE jobs SET status='queued',message='中断恢复' WHERE status IN ('running','publishing')")
    # 只清理有任务记录且已结束的内部暂存目录，跳过链接和目录联接。
    for folder in BASE.iterdir():
        if folder.is_dir() and not folder.is_junction() and not folder.is_symlink():
            old=rows('SELECT status FROM jobs WHERE id=?',folder.name)
            if old and old[0]['status'] not in LIVE:
                shutil.rmtree(folder,ignore_errors=True)
    last=0
    while not stop.wait(.4):
        try:
            if time.monotonic()-last>=POLL:
                schedule()
                last=time.monotonic()
            jobs=rows("SELECT * FROM jobs WHERE status IN ('queued','retrying') AND due<=? ORDER BY rowid LIMIT 1",time.time())
            if not jobs or not m.gate.acquire(False):
                continue
            job=jobs[0]
            key=job['id']
            try:
                with lock:
                    if not execute("UPDATE jobs SET status='running',message='扫描目录' WHERE id=? AND status IN ('queued','retrying')",key):
                        continue
                run(state,job)
            except Interrupted:
                pass
            except Exception as exc:
                log.exception('sync %s',key)
                with lock:
                    if one('jobs',key)['status'] in ('running','publishing'):
                        count=job['attempts']+1
                        status='retrying' if count<=3 and transient(exc) else 'failed'
                        execute('UPDATE jobs SET status=?,attempts=?,due=?,message=? WHERE id=?',
                            status,count,time.time()+10*2**(count-1),str(exc)[:300],key)
                        if job['mode']=='auto':
                            execute('UPDATE sources SET due=?,error=? WHERE id=?',time.time()+600,str(exc)[:240],job['source'])
            finally:
                m.gate.release()
                if one('jobs',key)['status'] not in LIVE:
                    shutil.rmtree(BASE/key,ignore_errors=True)
        except Exception:
            log.exception('sync scheduler')
            stop.wait(3)


# 服务就绪后启动一个后台线程，退出时由服务生命周期等待其结束。
def start(state):
    stop.clear()
    t=threading.Thread(target=worker,args=(state,),name='folder-sync')
    t.start()
    return t
