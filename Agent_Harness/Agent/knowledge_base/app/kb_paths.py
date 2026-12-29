"""与 Agent 共用数据集选择，所有运行数据放在代码目录之外。"""
import sys
from pathlib import Path

AGENT = Path(__file__).resolve().parents[2]
if str(AGENT) not in sys.path:
    sys.path.append(str(AGENT))
from config import DATASETS_ROOT, USE_SMALLEST_DATASETS

BASE = DATASETS_ROOT / "RAG"
DOCUMENTS = BASE / "Documents"
STORAGE = BASE / "Milvus"
MODELS = STORAGE / "Models"
KNOWLEDGE = STORAGE / "Knowledge"
VERS = KNOWLEDGE / "versions"
HEAD = KNOWLEDGE / "active.json"
BACK = STORAGE / "Backups"
JOBS = STORAGE / "Jobs"
SYNC = STORAGE / "Sync"
RUN = STORAGE / "Run"
PREFIX = "ti_demo_small" if USE_SMALLEST_DATASETS else "ti_demo"
