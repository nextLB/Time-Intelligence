"""agent_harness_V1_0 全局配置。"""

from pathlib import Path


BASE_DIR = Path(__file__).resolve().parent

LOG_DIR = BASE_DIR / "logs"

LOG_FILE = LOG_DIR / "agent.log"


# ============================================================
# TCP 服务配置
# ============================================================

# 监听地址与端口（需与桌面 App 的连接配置保持一致）
HOST = "127.0.0.1"

PORT = 9000

# 单次 recv 缓冲区大小
RECV_SIZE = 4096

# accept 超时（秒），用于定期检查 running 标志
ACCEPT_TIMEOUT = 0.5


# ============================================================
# LangChain / 大模型配置
# ============================================================

# OpenAI 兼容接口地址
BASE_URL = "https://api.deepseek.com"

# 默认模型；客户端 connect 时传入 model 则以客户端为准
MODEL = "deepseek-flash"

# 生成温度
TEMPERATURE = 0.7

# 系统提示词
SYSTEM_PROMPT = (
    "你是 Agent Harness V1.0 的对话助手。"
    "当前具备的能力如下："
    "1、对话"
)


# ============================================================
# RAG / 向量库配置（与 RAG/build_RAG.py 保持一致）
# ============================================================

RAG_MODEL_CACHE_DIR = Path(r"D:\Agent\Datasets\RAG\Models")

RAG_EMBED_MODEL_NAME = "BAAI/bge-small-zh-v1.5"

RAG_CHROMA_DIR = Path(r"D:\Agent\Datasets\RAG\chroma_db")

RAG_COLLECTION_NAME = "rag_docs"


# ============================================================
# RAG 开关与检索参数
# ============================================================

# 是否在每轮对话前做向量检索
RAG_ENABLED = True

# 每次检索返回的条数
RAG_TOP_K = 3


# ============================================================
# 工具调用配置
# ============================================================

# 是否启用工具调用（关闭后模型不会看到任何工具）
TOOL_CALLING_ENABLED = True

# 单轮对话内允许的最大工具调用轮数，防止模型反复调用死循环
MAX_TOOL_ROUNDS = 10


# ============================================================
# 历史会话存储配置
# ============================================================

# 是否启用历史会话保存（关闭后只在内存中保留当前对话）
HISTORY_ENABLED = True

# 历史会话根目录；每个用户 id 使用子目录 id_{user_id}
# 例如 user_id=1 时会话保存在 HISTORY_ROOT_DIR / "id_1"
HISTORY_ROOT_DIR = Path(r"D:\Agent\Datasets\User_History_Sessions")
