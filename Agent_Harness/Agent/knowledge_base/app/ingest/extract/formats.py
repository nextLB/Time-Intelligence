"""只读解析文档，不启动 Office、不执行宏，也不访问文档中的外部链接。"""
import re
import struct
import zipfile
from datetime import date, datetime
from pathlib import Path

from defusedxml.ElementTree import iterparse

from .text import read_text_auto


def block(s,section='',place=''):
    return {'type':'text','text':str(s).replace(chr(0),'').strip(),'section':section[:150],'place':place}

def page(number,blocks):
    return {'page':number,'ocr':False,'blocks':[b for b in blocks if b['text']]}

def result(pages):
    if not any(p['blocks'] for p in pages):raise ValueError('未找到可提取的正文，请检查隐藏内容、加密或纯图片文件')
    return {'pages':pages,'meta':{},'warnings':[]}

# 解压前检查 Office 文档的压缩包结构和大小。
def check_package(path):
    with zipfile.ZipFile(path) as z:
        parts=z.infolist()
        if len(parts)>15000 or sum(a.file_size for a in parts)>300*1024**2:
            raise ValueError('Office 解压后超过限制')
        for a in parts:
            if a.filename.lower().endswith('vbaproject.bin'):raise ValueError('不接受带有 VBA 宏的文件')
            if a.filename.endswith(('.xml','.rels')):
                with z.open(a) as f:
                    for _,e in iterparse(f,forbid_dtd=True):e.clear()

def text(v,fmt=''):
    if v is None:return ''
    if isinstance(v,(datetime,date)):return v.isoformat().removesuffix('T00:00:00')
    if isinstance(v,(float,int)) and not isinstance(v,bool):
        if re.fullmatch('0+',fmt) and len(fmt)>1:return str(int(v)).zfill(len(fmt))
        if re.fullmatch(r'0(\.0+)?%',fmt):return format(v,'.'+str(fmt.count('0')-1)+'%')
        if isinstance(v,float) and v.is_integer():return str(int(v))
    return str(v).strip()

# 将每行单元格与列名配对，保留工作表中的原始行号。
def table_lines(rows,section,locator):
    # 跳过单格标题，用第一个有效的多列行作为后续数据的字段名。
    header=None
    for n,cells in rows:
        data={k:v for k,v in cells.items() if v}
        if not data:continue
        if header is None:
            if len(data)>1:header=data
            line=' | '.join(data.values())
        else:
            line='；'.join(f"{header.get(k,'列'+str(k))}：{v}" for k,v in data.items())
        yield block(f'第{n}行　{line}',section,locator(n))

# 分别读取新旧工作簿，按工作表组织页面，不执行公式或宏。
def excel(path):
    pages=[]
    def add(idx,name,rows):
        sec='工作表 · '+name
        pages.append(page(idx,list(table_lines(rows,sec,lambda n:f'{name} · 第{n}行'))))
    if Path(path).suffix.lower()=='.xls':
        # 仅旧版 XLS 文件需要 xlrd，其他格式的解析进程无需加载。
        import xlrd
        book=xlrd.open_workbook(path,on_demand=True,formatting_info=True)
        try:
            for i,sh in enumerate(book.sheets()):
                if sh.visibility:continue
                if sh.nrows*sh.ncols>2000000:raise ValueError('表格范围过大，请拆分')
                def legacy():
                    for n in range(sh.nrows):
                        if sh.rowinfo_map.get(n) and sh.rowinfo_map[n].hidden:continue
                        row={}
                        for j,c in enumerate(sh.row(n)):
                            if sh.colinfo_map.get(j) and sh.colinfo_map[j].hidden:continue
                            v=c.value
                            if c.ctype==xlrd.XL_CELL_DATE:v=xlrd.xldate_as_datetime(v,book.datemode)
                            if c.ctype==xlrd.XL_CELL_BOOLEAN:v=bool(v)
                            fmt=book.format_map.get(book.xf_list[c.xf_index].format_key)
                            row[j+1]=text(v,fmt.format_str if fmt else '')
                        yield n+1,row
                add(i,sh.name,legacy())
        finally:book.release_resources()
    else:
        # 仅解析 XLSX 时加载 openpyxl，避免每个文件解析进程都加载它。
        import openpyxl
        check_package(path)
        opt={'keep_links':False}
        book=openpyxl.load_workbook(path,**opt)
        cache=None
        try:
            for i,sh in enumerate(book.worksheets):
                if sh.sheet_state!='visible':continue
                if sh.max_row*sh.max_column>2000000:raise ValueError('表格范围过大，请拆分')
                hidden={j for col in sh.column_dimensions.values() if col.hidden for j in range(col.min,col.max+1)}
                def modern():
                    nonlocal cache
                    for n,cells in enumerate(sh.iter_rows(),1):
                        if sh.row_dimensions.get(n) and sh.row_dimensions[n].hidden:continue
                        row={}
                        for j,c in enumerate(cells,1):
                            if j in hidden or c.value is None:continue
                            value=text(c.value,c.number_format)
                            if c.data_type=='f':
                                if cache is None:cache=openpyxl.load_workbook(path,data_only=True,**opt)
                                cv=cache[sh.title][c.coordinate].value
                                value='公式 '+value+('（未缓存结果）' if cv is None else '（文件缓存值 '+text(cv,c.number_format)+'）')
                            row[j]=value
                        yield n,row
                add(i,sh.title,modern())
        finally:
            book.close()
            if cache:cache.close()
    return result(pages)

# 按幻灯片提取文本框、组合形状和表格，保留原始页序以便引用。
def pptx_file(path):
    check_package(path)
    # 通过压缩包校验后再加载 PPTX 解析器，其他文件不需要它。
    from pptx import Presentation
    from pptx.enum.shapes import MSO_SHAPE_TYPE
    def shapes(items):
        for item in items:
            if item.shape_type==MSO_SHAPE_TYPE.GROUP:yield from shapes(item.shapes)
            elif item.has_table:
                for r in item.table.rows:
                    yield ' | '.join(c.text.strip() for c in r.cells if not c.is_spanned)
            elif item.has_text_frame:yield item.text.strip()
    pages=[]
    for i,slide in enumerate(Presentation(path).slides):
        if slide._element.get('show') in ('0','false'):continue
        loc=f'幻灯片 {i+1}'
        title=slide.shapes.title
        sec=loc+(' · '+title.text.strip() if title is not None else '')
        body='\n'.join(s for s in shapes(slide.shapes) if s)
        pages.append(page(i,[block(body,sec,loc)]))
    return result(pages)

# 解析标题层级、正文、代码和表格，使用块起始行定位引用。
def markdown(path):
    # 只有 Markdown 文档需要该解析器，避免其他格式依赖它。
    from markdown_it import MarkdownIt
    raw=read_text_auto(path)
    if chr(0) in raw:raise ValueError('请使用 UTF-8 或 GB18030 文本')
    lines=raw.splitlines()
    tokens=MarkdownIt('commonmark').enable('table').parse(raw)
    blocks=[];stack=[];table=False;header=None;heading=0
    def emit(s,n):
        if s.strip():blocks.append(block(s,' > '.join(v for _,v in stack),f'第{n}行'))
    for t in tokens:
        if t.type=='heading_open':heading=int(t.tag[1])
        elif t.type=='table_open':table=True;header=None
        elif t.type=='table_close':table=False
        elif t.type=='tr_open':row=[];rn=t.map[0]+1
        elif t.type=='tr_close':
            if header is None:header=row
            else:emit('；'.join(f'{k}：{v}' for k,v in zip(header,row)),rn)
        elif t.type=='inline':
            if table:row.append(t.content);continue
            if not t.map:continue
            if heading:
                stack=[v for v in stack if v[0]<heading]+[(heading,t.content)]
                heading=0
            else:emit(t.content,t.map[0]+1)
        elif t.type in ('fence','code_block'):emit(t.content,t.map[0]+1)
    return result([page(0,blocks)])

# 将带位置标记的内容块组织为检索片段，并按章节汇总原文。
def parts(doc):
    rows=[];secs={}
    for pg in doc['pages']:
        for b in pg['blocks']:
            sec=b['section'];n=pg['page']
            row=secs.setdefault(sec,dict(doc_id=doc['doc_id'],section=sec,first_page=n,last_page=n,lines=[]))
            row['lines'].append(b['text']);row['last_page']=n
            rows.append(dict(section=sec,page=n,body=b['text'],kind='text',place=b['place']))
    for row in secs.values():
        row['text']='\n'.join(row.pop('lines'))
        row['chars']=len(row['text'])
    return rows,list(secs.values()),dict(dup=0,short=0)

def binary_ppt(path):
    """解析旧版 PPT 时沿当前编辑记录链查找幻灯片，避免读入已废弃的历史记录。"""
    # 仅旧版 PPT 使用 OLE 容器，按格式加载解析库。
    import olefile
    with olefile.OleFileIO(path) as ole:
        if ole.exists('EncryptedSummary'):raise ValueError('请先解除演示文稿加密')
        user=ole.openstream('Current User').read()
        blob=ole.openstream('PowerPoint Document').read()
    u32=lambda b,off:struct.unpack_from('<I',b,off)[0]
    if u32(user,12)!=0xe391c05f:raise ValueError('加密或不支持的 PPT，请另存为 PPTX')
    def rec(off,end):
        flags,kind,n=struct.unpack_from('<HHI',blob,off)
        a=off+8
        if a+n>end:raise ValueError('PPT 记录不完整')
        return flags,kind,a,a+n
    def children(a,b):
        while a+8<=b:
            r=rec(a,b)
            yield r
            a=r[3]
    ptr=u32(user,16);seen=set();offsets={};doc=None
    while ptr:
        if ptr in seen or len(seen)>4096:raise ValueError('PPT 编辑历史异常')
        seen.add(ptr)
        _,kind,a,b=rec(ptr,len(blob))
        if kind!=4085:raise ValueError('无效 PPT 编辑记录')
        if doc is None:doc=u32(blob,a+16)
        _,kind,p,end=rec(u32(blob,a+12),len(blob))
        if kind not in (6001,6002):raise ValueError('无效 PPT 目录')
        while p<end:
            v=u32(blob,p);p+=4
            for j in range(v>>20):
                offsets.setdefault((v&0xfffff)+j,u32(blob,p));p+=4
        ptr=u32(blob,a+8)
    def obj(key,typ):
        _,kind,a,b=rec(offsets[key],len(blob))
        if kind!=typ:raise ValueError('PPT 对象类型异常')
        return a,b
    def content(r,depth=0):
        flags,k,a,b=r
        if depth>32:raise ValueError('PPT 嵌套过深')
        if k in (4000,4008):
            s=blob[a:b].decode('utf-16-le' if k==4000 else 'latin1',errors='replace').strip()
            if s:yield s.replace('\r','\n')
        elif flags&15==15 or k==0xf00d:
            for sub in children(a,b):yield from content(sub,depth+1)
    slides=[]
    for flags,k,a,b in children(*obj(doc,1000)):
        if k!=4080 or flags>>4:continue
        for r in children(a,b):
            if r[1]==1011:
                slides.append(list(content((15,1006,*obj(u32(blob,r[2]),1006)))))
            elif slides:slides[-1].extend(content(r))
    return result([page(i,[block('\n'.join(dict.fromkeys(ss)),f'幻灯片 {i+1}',f'幻灯片 {i+1}')]) for i,ss in enumerate(slides)])
