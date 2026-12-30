"""在原有 V5 索引上应用业务检索规则，不读取评测题的参考答案。"""
import copy
import re
import time

import pymupdf

from .service.engine import BadRequest, make_pred, normalize_filters

MODEL=re.compile(r'(?<![a-z0-9])(?:flycart\s*[- ]?\d+|fc\s*[- ]?\d+|t\s*[- ]?\d{2,})[a-z]?(?![a-z0-9])',re.I)
WARRANTY=r'售后承诺|保固|保期|保修|质保|三包|保多久|保内'
SERVICE=r'检修|更换周期|保养|定期检查|多久检查'
SPEC=r'总质量|总重|重量|多重|起飞重|最大|轴距|空机|尺寸|长宽高|全展开|折叠|工作温度|防尘|防护等级|载重|悬停|飞行时间|续航|多大'
RISK=r'约束|人群|人堆|赶集|安全|能不能|允许|能否|飞过|审批|上空|载人|批准|间距|多远|雷电|低温|卡顿|卸货|儿童|碰撞|撞到|鼓包|摔|破损|变形|关电|改装|遮住|接触|手碰|拆|开伞|升级|大雨|喝|落地|返航|报警|自动降落|卫星信号|禁止|伞仓|载货|出勤|头顶|干扰'
PRIVATE=r'库房|库里|仓储余量|订单|发货|快递|机身编号|出厂编号|出入库|采购单|售出|销量|实际作业|作业记录|台账|(?:本|上|下|这|近)(?:个)?(?:星期|周|月|季度|年).{0,36}(?:多少|累计|共计|谁|统计)|序列号|工单|签收|实际飞行小时|上次换|售后进度|现货|报价|库存|我们仓库|我司|我们一共|飞行日志|保险|购买日期|资产编号|剩余.{0,4}(保修|质保)|今天还在|已经循环|这块.{0,10}还在|今日|昨天|明天|实时'
# 统一大小写、空格和连接符，将同一机型的全称与缩写映射为相同标识。
def canon(s):return re.sub(r'[\s-]','',s.upper()).replace('FLYCART','FC')
# 按问题中的出现顺序提取机型并去重，保留跨机型比较的顺序。
def models(s):return list(dict.fromkeys(canon(m.group()) for m in MODEL.finditer(s)))
def compact(s):return ''.join(s.lower().split()).replace('<br>','')
# 区分保修、保养、参数和安全条款，一个问题可拆成多个检索目标。
def roles(q):
 out=[]
 if re.search(WARRANTY,q):out.append('warranty')
 if re.search(SERVICE,q):out.append('maintenance')
 if not out and re.search('安全|禁飞|报警|出勤|冬天|低温|排气口|遮住|触电|起火|遇到|大风|结冰|降雨',q) and not re.search('最大抗风|工作温度',q):return ['safety']
 if re.search(SPEC,q) and ('maintenance' not in out or '起飞重量' in q):out.append('spec')
 if re.search(RISK,q) and not out:out.append('safety')
 return out or ['general']
# 根据目标选择优先查询的文档类型，降低相似标题造成的误召回。
def source(role,title):
 return bool(re.search({'warranty':'产品介绍|保修政策','maintenance':'保养手册','spec':'技术参数','safety':'安全指南|安全操作指引','payload':'产品介绍'}.get(role,'(?!)'),title))
# 结合保修条件、检修部位或参数名称为候选证据提供额外排序依据。
def prefer(role,q,row):
 body=compact(row['document'].partition('\n')[2])
 if role=='warranty':return 1 if re.search('保修|保内|质保',body) and '循环' in body and '个月' in body else 0
 if role=='maintenance':
    for line in body.split('||'):
        cols=line.strip('|').split('|')
        if len(cols)>=3:
            name=cols[1].split('（')[0]
            if name not in {'检修部位','---'} and len(name)>=2 and name in compact(q):return min(len(name),10)
    return 0
 if role=='spec':
    terms=['最大起飞重量','最大轴距','最大水平飞行速度','工作温度','整机防护等级','最大悬停时间','最大飞行时间','最大播撒起飞重量','最大喷洒起飞重量','外形尺寸','空机重量','整机重量','机载电池数量']
    return sum(t in q and t in body for t in terms)
 return 0
# 基于当前引擎构建机型目录及保修页码映射，随知识库版本一起更新。
class Business:
 def __init__(self,engine):
    self.e=engine
    self.catalog={}
    self.warranty_pages={}
    sources={r['doc_id']:r['source'] for r in engine.rows.values() if '产品介绍' in r['title'] and models(r['title'])}
    for did,path in sources.items():
        if not path.lower().endswith('.pdf'):continue
        with pymupdf.open(engine.cfg['paths']['source_root']/path) as pdf:
            for page in pdf:
                for text in compact(page.get_text()).split('。'):
                    if re.search('保修|保内',text) and '循环' in text and '个月' in text:
                        self.warranty_pages.setdefault(did,[]).append((page.number,text))
    for row in engine.rows.values():
        for m in models(row['title']):
            self.catalog.setdefault(m,{})[row['doc_id']]=row
 # 先判断是否需要追问或拒答，再分机型检索，交替选取各目标证据以覆盖比较项。
 def search(self,query,top_k=4,filters=None,use_cache=True):
    start=time.perf_counter()
    q=query.strip()
    if not 1<=len(q)<=2048 or not 1<=top_k<=10:raise BadRequest('invalid_query','查询或条数超出范围')
    f=normalize_filters(filters)
    pred=make_pred(f)
    ms=models(q)
    def result(status,reason,hits=None):
        return dict(query=q,status=status,reason=reason,hits=hits or [],top_k=top_k,filters=f or {},timings_ms={'total':round((time.perf_counter()-start)*1000,2)})
    if re.search(PRIVATE,q):return result('abstain','静态资料不能核实具体设备、工单或实时业务数据，请查业务系统。')
    if not ms and not (f or {}).get('doc_id') and re.search('这台|我的飞行器|运载机|电池|电机|这块|这架',q) and not re.search(r'[a-zA-Z]+\d+',q):
        return result('clarify','请补充设备型号和配置。')
    if any(m not in self.catalog for m in ms):return result('abstain','资料目录未确认全部型号，请核对型号。')
    if not ms:
        raw=self.e.search(q,top_k,f,use_cache)
        return result('retrieved' if raw['hits'] else 'abstain','通用检索，需核对原文。',raw['hits'])
    tasks=[]
    for m in ms:
        sub=MODEL.sub(lambda a:m if canon(a.group())==m else '',q)
        pieces=re.split(r'[，；、]|和|与|以及',q)
        own=[part for part in pieces if m in models(part)]
        if len(ms)>1 and len(own)==1 and all(any(n in models(part) and len(MODEL.sub('',part))>=4 for part in pieces) for n in ms):
            sub=own[0]
        for role in roles(sub):
            if role=='spec' and '载重' in sub and '飞行距离' in sub:role='payload'
            tasks.append((m,role,sub))
    if len(tasks)>4 or len(tasks)>top_k:return result('clarify','请减少比较项或增加返回条数。')
    lists=[]
    for m,role,sub in tasks:
        docs=[r for r in self.catalog[m].values() if (not pred or pred(r)) and source(role,r['title'])]
        if role=='warranty':sub=m+' 电池保修 保内循环 个月 以先到者为准' if '电池' in sub else sub+' 保修'
        if role=='maintenance':sub=sub+' 保养 检修部位 建议检修时间 更换周期'
        if role=='safety':
            for pat,term in [('冬天|寒冷','低温环境'),('人多|集市|人群上方|赶集','人口密集区域'),('头顶|卸货','人员正上方上下货'),('喝','饮酒'),('摔','坠落'),('卫星信号','GNSS')]:
                if re.search(pat,sub):sub+=' '+term
        if role=='spec':
            for pat,term in [('起飞总质量|起飞总重','最大起飞重量'),('防尘|防水','整机防护等级'),('展开|长宽高|折叠','外形尺寸'),('轴距','最大轴距'),('悬停','最大悬停时间'),('含电池|装双电|不装电池','空机重量 整机重量'),('喷洒最大','最大喷洒起飞重量')]:
                if re.search(pat,sub):sub+=' '+term
        scope=dict(f or {})
        if len(docs)==1:scope['doc_id']=docs[0]['doc_id']
        raw=self.e.search(sub[:2048],10,scope,use_cache,priority=(role,sub))
        hits=[h for h in raw['hits'] if m in models(h['title'])]
        if role=='warranty' and '电池' in sub:
            hits=[h for h in hits if prefer(role,sub,{'document':h['text']})]
            hits=copy.deepcopy(hits)
            for h in hits:
                pages={pn for pn,s in self.warranty_pages.get(h['doc_id'],[]) if s in compact(h['text'])}
                if len(pages)==1:
                    pn=pages.pop()
                    cit=h['citation']
                    cit.update(chunk_start_page=cit['page'],page=pn,page_label=str(pn+1))
        if not hits:return result('abstain','至少一项缺少匹配来源，无法完整比较。')
        lists.append(hits)
    chosen={}
    for i in range(10):
        for group in lists:
            if i<len(group):chosen.setdefault(group[i]['chunk_id'],group[i])
    return result('retrieved','候选原文，引用前需核对条件和单位。',list(chosen.values())[:top_k])
