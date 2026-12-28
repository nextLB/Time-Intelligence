from __future__ import annotations

from functools import lru_cache
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parent.parent


# 缓存基础配置，版本管理器复制后再填入实际目录和集合名称。
@lru_cache(maxsize=1)
def load_config(path: str | None = None) -> dict:
    p = Path(path) if path else ROOT / "config.yaml"
    cfg = yaml.safe_load(p.read_text(encoding="utf-8"))
    from kb_paths import DOCUMENTS, MODELS, PREFIX, KNOWLEDGE
    cfg["milvus"]["collection"] = PREFIX
    cfg["paths"]["source_root"] = DOCUMENTS
    cfg["paths"]["model_dir"] = MODELS / "embed"
    cfg["paths"]["data_dir"] = KNOWLEDGE / "data"
    return cfg


# 确保解析、清洗和报告目录存在，供各入库阶段共享。
def data_dir(cfg: dict | None = None) -> Path:
    cfg = cfg or load_config()
    d: Path = cfg["paths"]["data_dir"]
    for sub in ("", "extracted", "cleaned", "reports"):
        (d / sub).mkdir(parents=True, exist_ok=True)
    return d
