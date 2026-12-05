# Try_Agent

## agent_harness_V1_0的使用

    分为Agent侧和Harness_app侧

    本地测试运行

        首先启动配置好的独立的虚拟环境
        
            启动引擎侧: ./run_engine.ps1
            启动用户侧: ./run_windows_app.ps1
    
    run_android_app.ps1用于打包发布安卓手机版本的应用APP，package_windows.ps1用于打包发布windows系统上的应用APP



### Agent中重点说明 ------ UserSession 对外属性（engine.py 直接读取）

| 属性 | 用途 | engine.py 位置 |
|---|---|---|
| `user_id` | 日志、身份校验、ID 回收 | 490, 729, 1103, 1111, 1174, 1201, 1223, 1263, 1273, 1295, 1304, 1345, 1374 |
| `sk_key` | 身份校验 | 1201 |
| `conversation_id` | `connected` 回执 | 942 |
| `conversation_title` | `connected` 回执 | 943 |
| `history_store` | 判断历史功能是否启用（直接判 `None`） | 1322 |

> 注意：`history_store` 是内部实现细节却被 engine 直接判空，耦合较重。建议后续暴露成 `history_enabled` 之类的属性/方法，engine 再改为调用它。



### Agent中重点说明 ------ UserSession 对外方法（engine.py 调用）

| 方法 | 签名/返回值 | engine.py 位置 |
|---|---|---|
| `send` | `send(event: dict) -> bool` | 多处（949, 957, 976, 983, 1015, 1022, 1036, 1045, 1054, 1066, 1096, 1116, 1129, 1151, 1202, 1225, 1231, 1251, 1266, 1277, 1297, 1308, 1323, 1332, 1347, 1353） |
| `close` | `close() -> None` | 327, 492, 731, 1385 |
| `save_current_conversation` | `save_current_conversation(strict=?, force=?)` | 裸调用 491, 730, 1384；带参 1339（`strict=True, force=True`） |
| `try_begin_infer` | `try_begin_infer() -> bool` | 982, 1115 |
| `run_chat` | `run_chat(text: str)`（线程 target） | 990 |
| `run_multimodal_hybrid` | `run_multimodal_hybrid(text, images: list[dict])` | 1123（`args=(text, forward_images)`） |
| `resolve_client_tool_result` | `(call_id: str, payload: dict) -> bool` | 1167 |
| `list_history` | `list_history() -> list[dict]` | 948, 1220 |
| `load_conversation` | `load_conversation(conversation_id: str) -> dict` | 1260（结果 `**payload` 展开） |
| `new_conversation` | `new_conversation() -> dict` | 1292（结果 `**payload` 展开） |
| `conversation_summary` | `conversation_summary() -> dict`，需含 `message_count` | 1329, 1355 |

> 行号按当前 `engine.py` 记录，代码调整后请同步更新。




