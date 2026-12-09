"""加载引擎版本信息。

版本号的唯一来源是同目录下的 engine_version_info.json。
修改该文件中的 Version 后，重启引擎即可生效。
"""

import json
import logging
from pathlib import Path


logger = logging.getLogger("agent_engine")


_VERSION_FILE = Path(__file__).resolve().with_name(
    "engine_version_info.json"
)

_DEFAULTS = {
    "SchemaVersion": 1,
    "ProductName": "Agent Harness",
    "Version": "V0.0",
}


def _load_version_info() -> dict:
    """读取并校验版本文件；失败时回退默认值。"""
    try:
        data = json.loads(
            _VERSION_FILE.read_text(encoding="utf-8-sig")
        )

        if not isinstance(data, dict):
            raise ValueError("版本文件必须是 JSON 对象")

        version = data.get("Version")
        product_name = data.get("ProductName")

        if not isinstance(version, str) or not version.strip():
            raise ValueError("版本文件缺少有效的 Version")

        if (
            not isinstance(product_name, str)
            or not product_name.strip()
        ):
            raise ValueError(
                "版本文件缺少有效的 ProductName"
            )

        merged = {**_DEFAULTS, **data}
        merged["Version"] = version.strip()
        merged["ProductName"] = product_name.strip()
        return merged

    except Exception:
        logger.exception(
            f"读取版本文件失败，使用默认值：{_VERSION_FILE}"
        )
        return dict(_DEFAULTS)


VERSION_INFO = _load_version_info()
VERSION = VERSION_INFO["Version"]
VERSION_NUMBER = VERSION.lstrip("Vv")
PRODUCT_NAME = VERSION_INFO["ProductName"]
FULL_NAME = f"{PRODUCT_NAME} {VERSION}"


__all__ = [
    "VERSION_INFO",
    "VERSION",
    "VERSION_NUMBER",
    "PRODUCT_NAME",
    "FULL_NAME",
]
