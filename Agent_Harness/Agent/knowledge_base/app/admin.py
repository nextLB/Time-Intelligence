import io
import json
import re
import zipfile
from pathlib import Path, PureWindowsPath

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import FileResponse

from .manager import BACK, JOBS, ROOT, dispatch, read
from .service.main import _check_token, state


# 复用服务令牌校验。写操作还要核对网页来源和管理端请求头。
def auth(request:Request):
    _check_token(request)
    if request.method=='POST':
        if request.headers.get('origin') not in ['http://127.0.0.1:18104','http://localhost:18104'] or request.headers.get('x-ds3')!='1':
            raise HTTPException(403,'请从本机管理页操作')
router=APIRouter(dependencies=[Depends(auth)])
# 按 Windows 路径规则逐段校验，阻止文件名携带目录分隔符或保留设备名。
def part(s):
    if not s or len(s)>110 or s!=s.strip(' .') or re.search(r'[<>:"/\\|?*\x00-\x1f]',s) or PureWindowsPath(s).is_reserved():
        raise ValueError('文件名或分类含有非法字符')
    return s
# 在交给解析器前检查扩展名、文件头和压缩包结构，手动上传和目录同步共用此入口。
def valid(name,blob,*,source=None):
    ext=Path(part(name)).suffix.lower()
    if ext not in ('.pdf','.docx','.txt','.csv','.xlsx','.xls','.pptx','.ppt','.md','.markdown') or not blob:raise ValueError('请选择非空 PDF、DOCX、TXT、CSV、Excel、PowerPoint 或 Markdown')
    if ext=='.pdf' and not blob.startswith(b'%PDF-'):raise ValueError('PDF 文件头异常')
    if ext in ('.xlsx','.pptx') and not zipfile.is_zipfile(source if source is not None else io.BytesIO(blob)):raise ValueError('文件格式异常或已加密')
    if ext in ('.xls','.ppt') and not blob.startswith(bytes.fromhex('D0CF11E0A1B11AE1')):raise ValueError('旧 Office 文件格式无效')
    if ext=='.docx':
        with zipfile.ZipFile(source if source is not None else io.BytesIO(blob)) as z:
            if 'word/document.xml' not in z.namelist() or sum(i.file_size for i in z.infolist())>300*1024**2:raise ValueError('DOCX 无效或解压后过大')
    if ext in ('.csv','.txt','.md','.markdown') and blob.startswith((b'%PDF-',b'PK\x03\x04',b'MZ')):raise ValueError('文件内容与扩展名不符')
@router.get('/test',include_in_schema=False)
def testpage():return FileResponse(ROOT/'web'/'test.html',headers={'Cache-Control':'no-store','X-Frame-Options':'DENY'})
# 汇总当前版本、文档、最近任务和备份，供管理页轮询。
@router.get('/manage')
def status():
    files=sorted(JOBS.glob('*.json'),reverse=True)
    return dict(version=state['version'],docs=state['items'],stats=state['engine'].health(),jobs=[read(p) for p in files[:40]],backups=[read(p) for p in sorted(BACK.glob('*.json'),reverse=True)])
# 只允许下载已登记的备份，客户端不能直接指定磁盘路径。
@router.get('/manage/backup/{key}')
def download(key:str):
    if not re.fullmatch(r'\d{8}-\d{6}-[0-9a-f]{8}',key) or not (BACK/(key+'.json')).exists():raise HTTPException(404,'备份不存在')
    return FileResponse(BACK/(key+'.zip'),filename='RAG Demo-'+key+'.zip')
# 把上传、更新和删除统一转换为变更列表，附上页面看到的版本号以识别过期操作。
@router.post('/manage/{action}')
async def submit(action:str,request:Request):
    if action not in ('upload','update','delete','backup','restore'):raise HTTPException(404)
    limit=128*1024**2
    if not 0<int(request.headers.get('content-length','0'))<=limit:raise HTTPException(413,'每批请求上限 128 MiB')
    try:
        async with request.form(max_files=20,max_fields=8) as form:
            version=form.get('version')
            did=form.get('id')
            item=next((d for d in state['items'] if d['doc_id']==did),None)
            if action in ('delete','update') and not item:raise ValueError('文档不存在')
            changes=[]
            if action=='delete':
                if len(state['items'])<=1:raise ValueError('不能删除最后一篇文档')
                changes.append((item['rel_path'],None,did))
            if action in ('upload','update'):
                files=form.getlist('file')
                if not files or (action=='update' and len(files)!=1):raise ValueError('请选择文件')
                category=form.get('category','').strip()
                dirs=[part(k) for k in category.split('/')] if category else []
                for f in files:
                    name=f.filename
                    blob=await f.read()
                    valid(name,blob)
                    rel='/'.join(dirs+[name])
                    if action=='update':
                        rel=item['rel_path']
                        if Path(rel).suffix.lower()!=Path(name).suffix.lower():raise ValueError('更新必须使用相同文件格式')
                    if len(rel)>145:raise ValueError('文件路径过长')
                    changes.append((rel,blob,did if action=='update' else None))
            key=dispatch(state,action,changes,form.get('backup',''),version)
            return {'id':key}
    except (ValueError,zipfile.BadZipFile) as exc:raise HTTPException(400,str(exc))


# 返回数据源和任务摘要。完整文件清单只在用户打开报告时读取。
@router.get('/manage/sync/status')
def sync_status():
    # 同步模块导入时会打开队列数据库，等服务取得运行锁后再加载。
    from .folder_sync import summary
    return summary()


# 按任务编号读取逐文件处理结果，供页面筛选和导出。
@router.get('/manage/sync/report/{key}')
def sync_report(key: str):
    # 同步模块复用本文件的校验函数，延迟到请求时导入以避免循环依赖。
    from .folder_sync import one
    try:
        job = one('jobs',key)
        job['report'] = json.loads(job['report'])
        return job
    except ValueError as exc:
        raise HTTPException(404,str(exc))


# 网页和命令行都通过这里入队，由后台工作线程统一写库。
@router.post('/manage/sync/{operation}')
def sync_action(operation: str, data: dict):
    # 注册路由时尚未取得运行锁，不能提前导入同步模块并初始化队列。
    from .folder_sync import action
    try:
        return {'id':action(operation,data)}
    except (ValueError, OSError, TypeError, KeyError, AttributeError) as exc:
        raise HTTPException(400,str(exc))


@router.get('/sync',include_in_schema=False)
def sync_page():
    return FileResponse(ROOT/'web'/'sync.html',headers={'Cache-Control':'no-store','X-Frame-Options':'DENY'})
