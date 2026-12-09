"""Agent Harness 启动入口。"""

import logging
from logging.handlers import RotatingFileHandler

from config import HOST, LOG_DIR, LOG_FILE, MODEL, PORT
from engine import AgentEngine
from version.version_info import FULL_NAME


logger = logging.getLogger("agent_engine")


def setup_logging() -> None:
    """初始化滚动文件日志，不向 stdout 输出普通日志。"""
    LOG_DIR.mkdir(parents=True, exist_ok=True)

    if logger.handlers:
        return

    logger.setLevel(logging.INFO)
    logger.propagate = False

    handler = RotatingFileHandler(
        LOG_FILE,
        maxBytes=5 * 1024 * 1024,
        backupCount=3,
        encoding="utf-8",
    )
    handler.setFormatter(
        logging.Formatter(
            "%(asctime)s [%(levelname)s] %(message)s",
            datefmt="%Y-%m-%d %H:%M:%S",
        )
    )

    logger.addHandler(handler)


def main() -> int:
    setup_logging()

    logger.info(f"{FULL_NAME} 后端启动")
    logger.info(f"监听地址：{HOST}:{PORT}")
    logger.info(f"默认模型：{MODEL}")

    print(
        f"{FULL_NAME} 已启动，监听 {HOST}:{PORT}"
        "（输入 stop 退出）"
    )

    engine = AgentEngine(HOST, PORT)

    try:
        engine.serve_forever()
    except OSError:
        logger.exception("Agent 引擎启动失败")
        print("启动失败：端口可能已被占用，请检查 config.py 中的 PORT。")
        return 1

    logger.info(f"{FULL_NAME} 后端退出")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
