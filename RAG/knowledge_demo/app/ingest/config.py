from __future__ import annotations

from functools import lru_cache
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parent.parent


@lru_cache(maxsize=1)
def load_config(path: str | None = None) -> dict:
    p = Path(path) if path else ROOT / "config.yaml"
    cfg = yaml.safe_load(p.read_text(encoding="utf-8"))
    cfg["paths"]["source_root"] = Path(cfg["paths"]["source_root"])
    cfg["paths"]["model_dir"] = Path(cfg["paths"]["model_dir"])
    cfg["paths"]["data_dir"] = ROOT / cfg["paths"]["data_dir"]
    return cfg


def data_dir(cfg: dict | None = None) -> Path:
    cfg = cfg or load_config()
    d: Path = cfg["paths"]["data_dir"]
    for sub in ("", "extracted", "cleaned", "reports"):
        (d / sub).mkdir(parents=True, exist_ok=True)
    return d
