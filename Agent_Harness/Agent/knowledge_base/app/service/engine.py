from __future__ import annotations

import heapq
import json
import math
import re
import sqlite3
import threading
import time
from collections import Counter, OrderedDict, defaultdict
from pathlib import Path

from pymilvus import MilvusClient

from ..ingest.config import load_config

FIELDS = ["chunk_id", "source", "document", "page", "page_label",
          "doc_id", "title", "category", "kind", "chunk_idx", "section"]
TOKEN_RE = re.compile(r"[一-鿿]+|[a-z0-9]+")
DOC_ID_RE = re.compile(r"^[0-9a-f]{12}$")
KINDS = {"xlsx","xls","pptx","ppt","md","pdf", "docx", "csv", "txt"}
EXPANDS = {"none", "neighbors", "section"}


class BadRequest(Exception):
    def __init__(self, code: str, message: str):
        self.code, self.message = code, message
        super().__init__(message)


class NotFound(Exception):
    def __init__(self, message: str):
        self.code, self.message = "not_found", message
        super().__init__(message)


class Busy(Exception):
    def __init__(self, message: str = "检索繁忙，请稍后重试"):
        self.code, self.message = "busy", message
        super().__init__(message)


def tokens(text: str):
    for word in TOKEN_RE.findall(text.casefold()):
        if "一" <= word[0] <= "鿿":
            yield from word
            for i in range(len(word) - 1):
                yield word[i:i + 2]
        else:
            yield word


# ----------------------------------------------------------------------------
# 过滤条件：白名单字段，只接受结构化参数
# ----------------------------------------------------------------------------

# 将允许的筛选项统一为内部格式，供向量检索和关键词检索共同使用。
def normalize_filters(raw) -> dict | None:
    if raw is None:
        return None
    if hasattr(raw, "model_dump"):
        raw = raw.model_dump()
    if not isinstance(raw, dict):
        raise BadRequest("invalid_filters", "filters 必须是对象")
    allowed = {"category_prefix", "kind", "doc_id"}
    extra = set(raw) - allowed
    if extra:
        raise BadRequest("invalid_filters", f"不支持的过滤字段: {sorted(extra)}")
    f = {}
    cp = raw.get("category_prefix")
    if cp:
        if not isinstance(cp, str) or len(cp) > 200 or any(c in cp for c in '"\\%'):
            raise BadRequest("invalid_filters", "category_prefix 非法")
        f["category_prefix"] = cp.rstrip("/")
    kind = raw.get("kind")
    if kind:
        if kind not in KINDS:
            raise BadRequest("invalid_filters", f"kind 只能是 {sorted(KINDS)}")
        f["kind"] = kind
    doc_id = raw.get("doc_id")
    if doc_id:
        if not isinstance(doc_id, str) or not DOC_ID_RE.match(doc_id):
            raise BadRequest("invalid_filters", "doc_id 应为 12 位十六进制")
        f["doc_id"] = doc_id
    return f or None


# 把已校验的条件转换为 Milvus 标量过滤表达式。
def milvus_expr(f: dict | None) -> str:
    if not f:
        return ""
    parts = []
    if f.get("doc_id"):
        parts.append(f'doc_id == "{f["doc_id"]}"')
    if f.get("kind"):
        parts.append(f'kind == "{f["kind"]}"')
    if f.get("category_prefix"):
        parts.append(f'category like "{f["category_prefix"]}%"')
    return " and ".join(parts)


# 在内存中应用对应条件，避免关键词召回绕过文档范围限制。
def make_pred(f: dict | None):
    if not f:
        return None

    def pred(row: dict) -> bool:
        if f.get("kind") and row.get("kind") != f["kind"]:
            return False
        if f.get("doc_id") and row.get("doc_id") != f["doc_id"]:
            return False
        if f.get("category_prefix") and not (row.get("category") or "").startswith(f["category_prefix"]):
            return False
        return True

    return pred


# ----------------------------------------------------------------------------
# BM25 在引擎加载时读取 Milvus 建立内存倒排索引，发布新版本时随新引擎重建。
# ----------------------------------------------------------------------------

# 记录词频和文档长度，按查询词命中程度计算稀疏检索得分。
class BM25Index:
    def __init__(self, rows: list[dict]):
        self.rows: dict[str, dict] = {r["chunk_id"]: r for r in rows}
        self.postings: dict[str, list[tuple[str, int]]] = defaultdict(list)
        self.length: dict[str, int] = {}
        for key, row in self.rows.items():
            text = " ".join([row.get("title") or "", row.get("category") or "",
                             row.get("section") or "", row.get("document") or ""])
            counts = Counter(tokens(text))
            self.length[key] = sum(counts.values())
            for term, freq in counts.items():
                self.postings[term].append((key, freq))
        self.avg = max(1.0, sum(self.length.values()) / max(1, len(self.rows)))

    def search(self, query: str, limit: int, pred=None, k1: float = 1.5, b: float = 0.75) -> dict[str, float]:
        scores: dict[str, float] = defaultdict(float)
        for term in sorted(set(tokens(query))):
            matches = self.postings.get(term, ())
            if not matches:
                continue
            idf = math.log((len(self.rows) + 1) / (len(matches) + 0.5))
            for key, tf in matches:
                if pred is not None and not pred(self.rows[key]):
                    continue
                norm = k1 * (1 - b + b * self.length[key] / self.avg)
                scores[key] += idf * tf * (k1 + 1) / (tf + norm)
        return dict(heapq.nlargest(limit, scores.items(), key=lambda pair: pair[1]))


# ----------------------------------------------------------------------------
# 模型：BGE-small-zh-v1.5 编码 + BGE-reranker-base 精排
# ----------------------------------------------------------------------------

class Models:
    def __init__(self, cfg: dict, svc: dict):
        # 仅在首次创建模型时加载 PyTorch 和 Transformers，查询配置和复用旧模型时无需加载。
        import torch
        from transformers import AutoModel, AutoModelForSequenceClassification, AutoTokenizer

        self.torch = torch
        self.device = "cuda" if not cfg.get("cpu_only") and torch.cuda.is_available() else "cpu"
        enc_path = str(cfg["paths"]["model_dir"])
        self.et = AutoTokenizer.from_pretrained(enc_path, local_files_only=True)
        self.encoder = AutoModel.from_pretrained(enc_path, local_files_only=True).eval().to(self.device)
        rr = str(svc["reranker_dir"])
        self.rt = AutoTokenizer.from_pretrained(rr, local_files_only=True)
        self.reranker = AutoModelForSequenceClassification.from_pretrained(
            rr, local_files_only=True,
            dtype=torch.float16 if self.device == "cuda" and svc.get("fp16", True) else torch.float32).eval().to(self.device)

    # 查询向量与入库向量采用相同的首位表示和归一化方式。
    def encode_query(self, query: str) -> list[float]:
        torch = self.torch
        with torch.inference_mode():
            x = self.et(query.strip().lower(), truncation=True, max_length=512,
                       return_tensors="pt").to(self.device)
            cls = self.encoder(**x).last_hidden_state[:, 0]
            return torch.nn.functional.normalize(cls)[0].tolist()

    # 把问题和候选原文成对输入精排模型，分批计算相关性分数。
    def rerank(self, query: str, docs: list[str], max_length: int, batch: int) -> list[float]:
        torch = self.torch
        out: list[float] = []
        with torch.inference_mode():
            for i in range(0, len(docs), batch):
                chunk = docs[i:i + batch]
                x = self.rt([query] * len(chunk), chunk, padding=True, truncation=True,
                            max_length=max_length, return_tensors="pt").to(self.device)
                out.extend(self.reranker(**x).logits.float().flatten().tolist())
        return out


# ----------------------------------------------------------------------------
# 引擎
# ----------------------------------------------------------------------------

# 每个版本独立加载文档和倒排表。切换版本时复用模型和推理锁，避免重复占用显存。
class Engine:
    def __init__(self, cfg: dict | None = None, shared=None):
        self.cfg = cfg or load_config()
        self.svc = self.cfg.get("service", {})

        self.db = MilvusClient(uri=self.cfg["milvus"]["uri"],
                               timeout=self.cfg["milvus"].get("timeout", 12))
        self.coll = self.cfg["milvus"]["collection"]
        if not self.db.has_collection(self.coll):
            raise RuntimeError(f"collection not found: {self.coll}")
        self.db.load_collection(self.coll)
        rows: list[dict] = []
        it = self.db.query_iterator(collection_name=self.coll, batch_size=500,
                                    output_fields=FIELDS, filter="", consistency_level="Strong")
        try:
            while True:
                batch = it.next()
                if not batch:
                    break
                rows.extend(batch)
        finally:
            it.close()
        if not rows and not self.cfg.get("allow_empty"):
            raise RuntimeError("empty collection")
        self.bm25 = BM25Index(rows)
        self.rows = self.bm25.rows
        self.component_index=defaultdict(list)
        for cid,row in self.rows.items():
            if '保养手册' in row['title'] and '检修部位' in row['document']:
                for line in row['document'].splitlines():
                    cols=line.strip('|').split('|')
                    if len(cols)>3 and cols[1] not in ['检修部位','---']:
                        name=''.join(cols[1].lower().split()).split('（')[0]
                        if len(name)>=2:self.component_index[name].append(cid)
        self.models = shared.models if shared else Models(self.cfg, self.svc)
        self.lock = shared.lock if shared else threading.Lock()
        self.cache: OrderedDict = OrderedDict()
        self._load_fetch_data()
        if self.rows.keys()!=self.chunks.keys() or any(
            r[f]!=self.chunks[k][f] for k,r in self.rows.items()
            for f in ('doc_id','page','document','chunk_idx')
        ):
            raise RuntimeError("Milvus and local fetch files differ")
        self.ready = True
        if rows:
            self.search("知识库检索预热", 1, None, False)

    # ---------- fetch 数据 ----------
    # 读取本地分块和章节，建立按编号、章节及文档内顺序回查的映射。
    def _load_fetch_data(self) -> None:
        data: Path = self.cfg["paths"]["data_dir"]
        self.chunks: dict[str, dict] = {}
        self.by_doc: dict[str, list[dict]] = defaultdict(list)
        with open(data / "chunks.jsonl", encoding="utf-8") as f:
            for line in f:
                if not line.strip():
                    continue
                c = json.loads(line)
                self.chunks[c["chunk_id"]] = c
                self.by_doc[c["doc_id"]].append(c)
        for lst in self.by_doc.values():
            lst.sort(key=lambda c: c["chunk_idx"])
        self.sibling: dict[tuple[str, int], dict] = {
            (c["doc_id"], c["chunk_idx"]): c for c in self.chunks.values()
        }
        self.sections: dict[tuple[str, str], dict] = {}
        with open(data / "sections.jsonl", encoding="utf-8") as f:
            for line in f:
                if not line.strip():
                    continue
                s = json.loads(line)
                self.sections[(s["doc_id"], s.get("section") or "")] = s
        conn = sqlite3.connect((data/'state.sqlite3').as_uri()+'?mode=ro',uri=True)
        conn.row_factory=sqlite3.Row
        self.docs_meta: dict[str, dict] = {}
        for r in conn.execute("SELECT doc_id, rel_path, title, category, kind, pages, metrics FROM assets"):
            try:
                m = json.loads(r["metrics"]) if r["metrics"] else {}
            except Exception:
                m = {}
            self.docs_meta[r["doc_id"]] = {
                "doc_id": r["doc_id"], "rel_path": r["rel_path"], "title": r["title"] or "",
                "category": r["category"] or "", "kind": r["kind"] or "",
                "pages": r["pages"], "chunk_count": int(m.get("chunk_count") or 0),
            }

        conn.close()

    def _doc_meta(self, doc_id: str) -> dict:
        m = self.docs_meta.get(doc_id) or {}
        return {"title": m.get("title", ""), "category": m.get("category", "")}

    def _truncate(self, text: str) -> tuple[str, bool]:
        limit = int(self.svc.get("fetch_max_chars", 20000))
        if len(text) > limit:
            return text[:limit], True
        return text, False

    @staticmethod
    def _chunk_out(c: dict) -> dict:
        return {
            "chunk_id": c["chunk_id"], "doc_id": c["doc_id"], "title": c["title"],
            "category": c["category"], "section": c.get("section") or "",
            "chunk_idx": c["chunk_idx"], "page": c["page"], "page_label": c["page_label"],
            "text": c["document"], "has_table": bool(c.get("has_table")),
        }

    def _rerank_text(self, query: str, row: dict) -> str:
        """精排输入限长：保留上下文头，正文按查询词匹配度截取窗口（避免长表格块尾部被 tokenizer 截掉）。"""
        doc = row["document"]
        budget = int(self.svc.get("rerank_chars", 440))
        head, _, body = doc.partition("\n")
        if len(body) <= budget:
            return doc
        terms = {w for w in tokens(query) if len(w) >= 2}
        lower = body.casefold()
        step = max(1, budget // 4)
        starts = list(range(0, max(1, len(body) - budget), step)) + [len(body) - budget]

        def score(i: int) -> int:
            seg = lower[i:i + budget]
            return sum(len(w) for w in terms if w in seg)

        best = max(starts, key=score)
        return head[:80] + "\n" + body[best:best + budget]

    # ---------- 混合检索 ----------
    def search(self, query: str, top_k: int = 4, filters=None, use_cache: bool = True, priority=None) -> dict:
        query = (query or "").strip()
        if not (1 <= len(query) <= 2048):
            raise BadRequest("invalid_query", "query 长度需在 1..2048")
        if not (1 <= top_k <= 10):
            raise BadRequest("invalid_top_k", "top_k 需在 1..10")
        f = normalize_filters(filters)
        cfg = self.svc
        recall, pool, reserve = int(cfg.get("recall", 50)), int(cfg.get("pool", 20)), int(cfg.get("reserve", 4))
        rrf_k = float(cfg.get("rrf_k", 60))
        max_len, batch = int(cfg.get("max_length", 512)), int(cfg.get("batch", 4))
        cache_size, cache_seconds = int(cfg.get("cache_size", 128)), int(cfg.get("cache_seconds", 300))
        key = (query, priority, json.dumps(f or {}, ensure_ascii=False, sort_keys=True))
        start = time.perf_counter()
        if not self.lock.acquire(timeout=float(cfg.get("queue_timeout", 5))):
            raise Busy()
        timings: dict[str, float] = {}
        try:
            timings["queue"] = round((time.perf_counter() - start) * 1000, 2)
            cached = self.cache.get(key) if use_cache else None
            if cached and time.perf_counter() - cached[0] < cache_seconds:
                self.cache.move_to_end(key)
                hits_all, counts, cache_hit = cached[1], cached[2], True
            else:
                cache_hit = False
                t = time.perf_counter()
                qvec = self.models.encode_query(query)
                timings["embed"] = round((time.perf_counter() - t) * 1000, 2)

                t = time.perf_counter()
                expr = milvus_expr(f)
                res = self.db.search(collection_name=self.coll, data=[qvec], limit=recall,
                                     filter=expr, output_fields=["chunk_id"],
                                     timeout=self.cfg["milvus"].get("timeout", 12))[0]
                pred = make_pred(f)
                dense = {}
                for h in res:
                    cid = h["entity"]["chunk_id"]
                    if cid in self.rows and (pred is None or pred(self.rows[cid])):
                        dense[cid] = float(h["distance"])
                timings["dense"] = round((time.perf_counter() - t) * 1000, 2)

                t = time.perf_counter()
                sparse = self.bm25.search(query, recall, pred)
                timings["bm25"] = round((time.perf_counter() - t) * 1000, 2)

                t = time.perf_counter()
                # 按排名倒数融合两路结果，避免直接相加不同量纲的相似度和关键词得分。
                rrf: dict[str, float] = defaultdict(float)
                for channel in (dense, sparse):
                    for pos, cid in enumerate(channel, 1):
                        rrf[cid] += 1.0 / (rrf_k + pos)
                protected = set(list(dense)[:reserve] + list(sparse)[:reserve])
                # 从已过滤的召回结果中，最多保留两条标题和章节均明确匹配的候选。
                # 保护规则只影响进入精排的候选，不直接指定最终名次。
                if cfg.get('protect_section',False) and pool>len(protected):
                    compact=lambda s: ''.join(s.casefold().split())
                    question=compact(query)
                    explicit=[]
                    for cid in rrf:
                        row=self.rows[cid]
                        title=compact(row.get('title') or '')
                        section=compact(row.get('section') or '')
                        if len(title)>=4 and len(section)>=4 and title in question and section in question.replace(title,'',1):
                            explicit.append(cid)
                    protected.update(sorted(explicit,key=rrf.get,reverse=True)[:min(2,pool-len(protected))])
                boosts = {}
                if priority:
                    # business 也从本模块导入过滤函数，等引擎初始化完成后再取业务排序规则。
                    from ..business import prefer
                    if priority[0]=='maintenance' and f and f.get('doc_id'):
                        for part,ids in self.component_index.items():
                            if part in ''.join(priority[1].lower().split()):
                                for key_id in ids:
                                    if pred(self.rows[key_id]):rrf.setdefault(key_id,0.0)
                    for cid in rrf:
                        boosts[cid]=prefer(*priority,self.rows[cid])
                    best=[k for k in sorted(boosts,key=boosts.get,reverse=True) if boosts[k]]
                    protected.update(best[:min(4,max(0,pool-len(protected)))])
                keys = sorted(rrf, key=lambda k: (k not in protected, -rrf[k]))[:pool]
                keys = sorted(keys, key=lambda k: -rrf[k])
                docs = [self._rerank_text(query, self.rows[k]) for k in keys]
                # 仅对筛选后的候选执行精排，模型输出与候选列表按位置一一对应。
                logits = self.models.rerank(query, docs, max_len, batch) if keys else []
                final = dict(zip(keys, logits, strict=True))
                timings["rerank"] = round((time.perf_counter() - t) * 1000, 2)

                hits_all = []
                ordered=sorted(keys,key=lambda k:-(final[k]+min(6,boosts.get(k,0)*3)))
                if priority and priority[0]=='maintenance' and boosts:
                    # 优先匹配最长的完整部件名，避免短名称误中其他部件。
                    best_name=max(boosts.values())
                    if best_name:
                        ordered.sort(key=lambda k:boosts.get(k,0)!=best_name)
                for cid in ordered[:10]:
                    r = self.rows[cid]
                    hits_all.append({
                        "chunk_id": cid,
                        "doc_id": r["doc_id"],
                        "text": r["document"],
                        "title": r["title"] or "",
                        "category": r["category"] or "",
                        "scores": {"dense": dense.get(cid), "bm25": sparse.get(cid),
                                   "rrf": round(rrf.get(cid, 0.0), 6), "rerank": final[cid]},
                        "ranks": {
                            "dense": list(dense).index(cid) + 1 if cid in dense else None,
                            "bm25": list(sparse).index(cid) + 1 if cid in sparse else None,
                        },
                        "citation": {
                            "doc_id": r["doc_id"], "title": r["title"] or "",
                            "category": r["category"] or "", "section": r.get("section") or "",
                            "page": int(r["page"]), "page_label": str(r["page_label"]),
                            "source": r["source"], "location": self.chunks[cid].get("location",""),
                        },
                    })
                counts = {"dense": len(dense), "bm25": len(sparse),
                          "fused": len(keys), "reranked": len(final)}
                if use_cache and cache_size and hits_all:
                    self.cache[key] = (time.perf_counter(), hits_all, counts)
                    self.cache.move_to_end(key)
                    while len(self.cache) > cache_size:
                        self.cache.popitem(last=False)
            timings["total"] = round((time.perf_counter() - start) * 1000, 2)
            return {
                "query": query, "top_k": top_k, "filters": f or {},
                "cache_hit": cache_hit, "counts": counts,
                "hits": hits_all[:top_k], "timings_ms": timings,
            }
        finally:
            self.lock.release()

    # ---------- 原文回查 ----------
    # 按请求选择原文范围，对返回文本限长，控制下游上下文大小。
    def fetch(self, payload: dict) -> dict:
        if not isinstance(payload, dict):
            raise BadRequest("invalid_body", "请求体必须是 JSON 对象")
        expand = payload.get("expand", "none")
        if expand not in EXPANDS:
            raise BadRequest("invalid_expand", f"expand 只能是 {sorted(EXPANDS)}")

        if payload.get("chunk_ids") is not None:
            ids = payload["chunk_ids"]
            if not isinstance(ids, list) or not (1 <= len(ids) <= 20) or not all(isinstance(i, str) for i in ids):
                raise BadRequest("invalid_chunk_ids", "chunk_ids 需为 1..20 个字符串")
            out, missing, seen = [], [], set()

            def add(cid: str):
                if cid in seen:
                    return
                seen.add(cid)
                c = self.chunks.get(cid)
                if c is None:
                    missing.append(cid)
                else:
                    out.append(self._chunk_out(c))

            for cid in ids:
                add(cid)
            if expand == "neighbors":
                for cid in ids:
                    c = self.chunks.get(cid)
                    if c:
                        for nb_idx in (c["chunk_idx"] - 1, c["chunk_idx"] + 1):
                            nb = self._neighbor(c["doc_id"], nb_idx)
                            if nb:
                                add(nb)
            sections = []
            if expand == "section":
                seen_sec = set()
                for c in out:
                    k = (c["doc_id"], c["section"])
                    if k in seen_sec:
                        continue
                    seen_sec.add(k)
                    s = self.sections.get(k)
                    if s:
                        text, tr = self._truncate(s["text"])
                        sections.append({"doc_id": k[0], "section": k[1], "text": text,
                                         "first_page": s["first_page"], "last_page": s["last_page"],
                                         "chars": s["chars"], "truncated": tr})
            return {"chunks": out, "missing": missing, "sections": sections, "expand": expand}

        doc_id = payload.get("doc_id")
        if not doc_id:
            raise BadRequest("invalid_request", "需要 chunk_ids，或 doc_id + section/page")
        if not isinstance(doc_id, str) or not DOC_ID_RE.match(doc_id):
            raise BadRequest("invalid_doc_id", "doc_id 应为 12 位十六进制")

        if payload.get("page") is not None:
            try:
                page_no = int(payload["page"])
            except Exception:
                raise BadRequest("invalid_page", "page 需为整数") from None
            text = self._page_text(doc_id, page_no)
            text, tr = self._truncate(text)
            meta = self._doc_meta(doc_id)
            return {"doc_id": doc_id, "page": page_no, **meta, "text": text,
                    "chars": len(text), "truncated": tr}

        section = payload.get("section")
        if section is None:
            raise BadRequest("invalid_request", "需要 chunk_ids，或 doc_id + section/page")
        if not isinstance(section, str):
            raise BadRequest("invalid_section", "section 需为字符串（可为空串）")
        s = self.sections.get((doc_id, section))
        if s is None:
            raise NotFound(f"未找到该章节: doc_id={doc_id} section={section!r}")
        text, tr = self._truncate(s["text"])
        meta = self._doc_meta(doc_id)
        return {"doc_id": doc_id, "section": section, **meta, "text": text,
                "first_page": s["first_page"], "last_page": s["last_page"],
                "chars": s["chars"], "truncated": tr}

    # 只在同一文档内按序号查找相邻分块，防止跨文档拼接。
    def _neighbor(self, doc_id: str, idx: int) -> str | None:
        c = self.sibling.get((doc_id, idx))
        return c["chunk_id"] if c else None

    # 从清洗产物中回取指定页的原文，不重新解析上传文件。
    def _page_text(self, doc_id: str, page_no: int) -> str:
        path = self.cfg["paths"]["data_dir"] / "cleaned" / f"{doc_id}.json"
        if not path.exists():
            raise NotFound(f"没有该文档的清洗产物: {doc_id}")
        doc = json.loads(path.read_text(encoding="utf-8"))
        for pg in doc.get("pages", []):
            if int(pg.get("page", -1)) == page_no:
                parts = [b.get("text", "") for b in pg.get("blocks", []) if b.get("text")]
                return "\n\n".join(parts)
        raise NotFound(f"未找到该页: doc_id={doc_id} page={page_no}")

    # ---------- 文档目录 ----------
    def docs(self, category_prefix: str | None = None, kind: str | None = None) -> dict:
        if kind and kind not in KINDS:
            raise BadRequest("invalid_kind", f"kind 只能是 {sorted(KINDS)}")
        if category_prefix and any(c in str(category_prefix) for c in '"\\%'):
            raise BadRequest("invalid_category_prefix", "category_prefix 非法")
        prefix = (category_prefix or "").rstrip("/")
        out = []
        for doc_id in self.by_doc:
            meta = self.docs_meta.get(doc_id)
            if not meta:
                continue
            if kind and meta["kind"] != kind:
                continue
            if prefix and not meta["category"].startswith(prefix):
                continue
            out.append({"doc_id": doc_id, "title": meta["title"], "category": meta["category"],
                        "kind": meta["kind"], "pages": meta["pages"],
                        "chunk_count": len(self.by_doc[doc_id])})
        out.sort(key=lambda d: (d["category"], d["title"]))
        if len(out) > 200 and not prefix and not kind:
            pass
        return {"total": len(out), "docs": out}

    def ping(self) -> bool:
        try:
            return self.coll in self.db.list_collections()
        except Exception:
            return False

    def health(self) -> dict:
        return {"ready": bool(getattr(self, "ready", False)),
                "collection": self.coll,
                "chunks": len(self.chunks),
                "docs": len(self.by_doc),
                "sections": len(self.sections)}
