"""通过管理接口操作与网页共用的任务队列，避免命令行直接写数据库。"""
import argparse
import json
import os
import sys
from urllib.request import Request, build_opener, ProxyHandler
from urllib.error import HTTPError, URLError

base = 'http://127.0.0.1:18104'
# 将命令转换为本地管理请求，复用网页的令牌校验和任务队列。
def request(route, data=None):
    headers={'Origin':base,'X-DS3':'1','Content-Type':'application/json'}
    if token:=os.getenv('RAG_SERVICE_TOKEN'):
        headers['Authorization']='Bearer '+token
    req=Request(base+'/manage/sync/'+route,None if data is None else json.dumps(data).encode(),headers)
    try:
        with build_opener(ProxyHandler({})).open(req,timeout=30) as res:
            return json.load(res)
    except HTTPError as e:
        sys.exit(e.read().decode())
    except URLError as e:
        sys.exit(f'请先启动 Demo 服务。{e}')

p=argparse.ArgumentParser(description=__doc__)
p.add_argument('action',choices='add status scan run watch off retry report pause resume cancel remove'.split())
p.add_argument('id',nargs='?',help='数据源 ID，或 report/pause/resume/cancel 的任务 ID')
p.add_argument('--source',help='add 操作的目录')
p.add_argument('--name')
p.add_argument('--interval',type=int,default=600)
p.add_argument('--stable',type=int,default=30)
args=p.parse_args()
op=args.action
if op=='status':
    result=request('status')
elif op=='add':
    if not args.source or not args.name:
        p.error('add requires --source and --name')
    result=request(op,dict(name=args.name,path=os.path.abspath(args.source)))
elif not args.id:
    p.error('需要数据源或任务 ID')
elif op=='report':
    result=request('report/'+args.id)
elif op in ('watch','off'):
    result=request('settings',dict(id=args.id,auto=op=='watch',watch=True,seconds=args.interval,stable=args.stable))
else:
    result=request(op,dict(id=args.id))
print(json.dumps(result,ensure_ascii=False,indent=2))
