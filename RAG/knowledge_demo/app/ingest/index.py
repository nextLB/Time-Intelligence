from __future__ import annotations

import hashlib
import json
import time
from collections import defaultdict

from .config import load_config
from .state import connect, data_paths, now

VEC_DIM = 512


class Encoder:
    """BGE-small-zh-v1.5，CLS + L2 归一，与线上查询侧同口径。"""

    def __init__(self, cfg: dict):
        import torch
        from transformers import AutoModel, AutoTokenizer

        self.torch = torch
        path = str(cfg["paths"]["model_dir"])
        self.tok = AutoTokenizer.from_pretrained(path, local_files_only=True)
        self.model = AutoModel.from_pretrained(path, local_files_only=True).eval()
        if int(self.model.config.hidden_size) != VEC_DIM:
            raise ValueError(f"model hidden_size != {VEC_DIM}: {self.model.config.hidden_size}")
        self.device = "cuda" if torch.cuda.is_available() else "cpu"
        self.model.to(self.device)
        self.batch = int(cfg.get("embed", {}).get("batch_size", 32))
        self.max_len = int(cfg.get("embed", {}).get("max_length", 256))

    # 分批编码入库文本，每条向量的位置应与输入文本顺序一致。
    def encode(self, texts: list[str]) -> list[list[float]]:
        torch = self.torch
        vecs: list[list[float]] = []
        with torch.inference_mode():
            for i in range(0, len(texts), self.batch):
                batch = texts[i:i + self.batch]
                enc = self.tok(batch, padding=True, truncation=False,
                               return_tensors="pt")
                if enc['input_ids'].shape[1]>self.max_len:
                    raise ValueError('Encoding budget exceeded')
                enc=enc.to(self.device)
                cls = self.model(**enc).last_hidden_state[:, 0]
                cls = torch.nn.functional.normalize(cls.float(), dim=1)
                vecs.extend(cls.cpu().tolist())
        return vecs


# 将向量和分块正文、来源及页码组合为一条可检索记录。
def _milvus_row(c: dict, vec: list[float]) -> dict:
    return {
        "chunk_id": c["chunk_id"],
        "vector": vec,
        "document": c["document"],
        "source": c["source"][:1000],
        "page": int(c["page"]),
        "page_label": str(c["page_label"]),
        "doc_id": c["doc_id"],
        "title": (c["title"] or "")[:160],
        "category": (c["category"] or "")[:160],
        "kind": c["kind"],
        "chunk_idx": int(c["chunk_idx"]),
        "section": (c["section"] or "")[:160],
    }


# 已存在的集合直接加载。首次创建时设置向量维度、相似度度量和标量索引。
def ensure_collection(client, name: str, drop: bool = False) -> None:
    from pymilvus import DataType

    if drop: raise ValueError("No destructive rebuild")
    if client.has_collection(name):
        client.load_collection(name)
        return

    schema = client.create_schema(auto_id=False, enable_dynamic_field=False)
    schema.add_field("chunk_id", DataType.VARCHAR, max_length=64, is_primary=True)
    schema.add_field("vector", DataType.FLOAT_VECTOR, dim=VEC_DIM)
    schema.add_field("document", DataType.VARCHAR, max_length=65535)
    schema.add_field("source", DataType.VARCHAR, max_length=1024)
    schema.add_field("page", DataType.INT64)
    schema.add_field("page_label", DataType.VARCHAR, max_length=64)
    schema.add_field("doc_id", DataType.VARCHAR, max_length=32)
    schema.add_field("title", DataType.VARCHAR, max_length=512)
    schema.add_field("category", DataType.VARCHAR, max_length=512)
    schema.add_field("kind", DataType.VARCHAR, max_length=16)
    schema.add_field("chunk_idx", DataType.INT64)
    schema.add_field("section", DataType.VARCHAR, max_length=512)

    idx = client.prepare_index_params()
    idx.add_index(field_name="vector", index_type="AUTOINDEX", metric_type="COSINE")
    for field in ("doc_id", "category", "kind"):
        try:
            idx.add_index(field_name=field, index_type="INVERTED")
        except Exception as exc:
            print(f"[warn] scalar index {field}: {type(exc).__name__}: {exc}")
    client.create_collection(collection_name=name, schema=schema, index_params=idx)
    client.load_collection(name)


