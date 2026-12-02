# -*- coding: utf-8 -*-
"""飞书 MCP + DeepSeek(LangChain)实时对话助手
=====================================================================
功能总览
---------------------------------------------------------------------
本程序实现了一个「命令行 AI 助手」,它把两条能力串在了一起:

  1. 大模型大脑:通过 LangChain 调用 DeepSeek,理解你的自然语言意图;
  2. 飞书手脚:通过飞书官方远程 MCP(https://mcp.feishu.cn/mcp),
     让大模型能实际操作你的飞书云端数据(云文档等)。

运行时你只需要用中文描述想做什么,大模型会自动判断该调用哪个飞书
工具、传什么参数,执行后把结果用自然语言反馈给你。

技术链路:
  你(命令行输入)
    └─> DeepSeek 大模型 (LangChain 的 ChatOpenAI)
          └─> [按需] 飞书官方远程 MCP (JSON-RPC over HTTP)
                └─> 飞书云端(创建 / 读取 / 搜索云文档等)

代码分层(自上而下,便于阅读):
  ┌─ 1. 配置层   Config        —— 所有 key / 端点 / 开关都集中在这里
  ├─ 2. 认证层   Auth          —— 用 App ID/Secret 换 tenant_access_token(TAT)
  ├─ 2.5 OAuth   UAT           —— 用户授权,换 user_access_token(UAT)
  ├─ 3. 传输层   MCP Transport —— 封装 JSON-RPC 请求、会话管理
  ├─ 4. 工具层   Tools         —— 把飞书 MCP 工具动态注册成 LangChain Tool
  ├─ 5. 模型层   Agent         —— 组装 DeepSeek 大模型并绑定工具
  └─ 6. 对话层   Chat          —— 命令行交互 + 工具调用循环(ReAct)

重要说明:
  - 飞书 MCP 操作的是「云端数据」(云文档/知识库),不是桌面飞书窗口。
  - 你在桌面飞书客户端能看到云端同步结果,但 MCP 不会模拟点击窗口。
  - token/密钥请勿提交到代码仓库或公开分享。
=====================================================================
"""

import json

import requests
from langchain_core.tools import StructuredTool
from langchain_openai import ChatOpenAI
from pydantic import BaseModel, Field, create_model


# ============================================================================
# 第 1 层:配置层(Config)
# 所有需要手动填写的 key、端点、开关都集中在这里,其余代码不要改动。
# ============================================================================

class Config:
    """全局配置,集中管理所有常量与密钥。"""

    # ------------------------- DeepSeek 大模型 -------------------------
    DEEPSEEK_API_KEY = ""  # 你的 DeepSeek API Key(sk- 开头)
    DEEPSEEK_BASE_URL = "https://api.deepseek.com"             # DeepSeek 官方接口,一般不改
    DEEPSEEK_MODEL = "deepseek-chat"                           # 对话模型名,一般不改
    TEMPERATURE = 0.7                                          # 生成随机性(0 更稳,1 更发散)

    # ------------------------- 飞书 MCP -------------------------
    LARK_MCP_URL = "https://mcp.feishu.cn/mcp"                 # 飞书远程 MCP 端点,不改

    # 飞书应用凭证(飞书开放平台 -> 你的应用 -> 凭证与基础信息)
    LARK_APP_ID = ""                       # App ID,形如 cli_xxx
    LARK_APP_SECRET = ""       # App Secret,点「查看」复制

    # 允许本次会话调用哪些飞书 MCP 工具(逗号分隔)。
    # 飞书官方 MCP 目前开放的工具清单(云文档 7 个 + 通用 3 个):
    #   云文档: create-doc / fetch-doc / update-doc / search-doc
    #           / list-docs / get-comments / add-comments
    #   通用:   search-user(仅用户身份 UAT) / get-user / fetch-file
    # 说明:你当前用的是「应用身份 TAT」,云文档 7 个工具都支持;
    #       search-user 仅支持 UAT(用户身份),用 TAT 调会失败,故默认不列入。
    ALLOWED_TOOLS = (
        "create-doc,fetch-doc,update-doc,search-doc,"
        "list-docs,get-comments,add-comments,get-user,fetch-file"
    )

    # ------------------------- OAuth 用户授权(UAT) -------------------------
    # 用「用户身份 UAT」调用飞书 MCP,能让创建的文档直接归你个人所有,
    # 出现在你的主页/云盘,search-doc 也能搜到。这是解决「文档找不到」的正解。
    #
    # 本地回调地址:必须与飞书开放平台「安全设置 -> 重定向 URL」里配置的一致。
    # 首次使用前,请务必先去开放平台把下面这个地址加进「重定向 URL」。
    OAUTH_REDIRECT_URI = "http://localhost:8000/callback"

    # 本地回调服务监听端口(与上面 URI 的端口一致)
    OAUTH_PORT = 8000

    # OAuth 授权范围(scope)。这里申请云文档读写 + 搜索 + 用户信息等权限。
    # 注意:scope 里的权限名必须与飞书「权限管理」里的名称完全一致,
    #       写错会报 20043 错误。
    #   docx:document            —— 读写云文档(create-doc / update-doc 必需)
    #   docx:document:create     —— 创建云文档
    #   drive:drive              —— 云空间操作(可选,建到指定文件夹用)
    #   search:docs:read         —— 搜索云文档(search-doc)
    #   contact:user.base:readonly —— 读取用户信息(get-user)
    OAUTH_SCOPE = (
        "docx:document docx:document:create drive:drive "
        "search:docs:read contact:user.base:readonly"
    )

    # UAT 本地缓存文件(授权一次后,后续自动复用,避免每次扫码)
    UAT_CACHE_FILE = "feishu_uat.json"

    # ------------------------- 文档创建位置 -------------------------
    # 是否让 create-doc 自动把文档建到「你的个人云空间根目录」。
    #   注意:走 UAT 后,文档本身就归你个人所有,一般无需再指定 folder_token;
    #   此项可保留 False,或设为 True 让文档固定落到个人空间根目录。
    AUTO_ROOT_FOLDER = False

    # 若你已知某个具体文件夹的 token,可手动填在这里(形如 fldcnxxx);
    # 填了则优先用这个文件夹,忽略上面的自动获取。留空 "" 表示不指定。
    MANUAL_FOLDER_TOKEN = ""

    # 请求超时(秒)
    HTTP_TIMEOUT = 60


# ============================================================================
# 第 2 层:认证层(Auth)
# 飞书 MCP 需要 TAT(应用身份凭证,值以 t- 开头)。
# 它不像 App ID 那样是后台抄来的固定值,而是运行时用 App ID + App Secret
# 调用飞书接口「换取」出来的。本层负责换取并缓存它。
# ============================================================================

class LarkAuth:
    """飞书访问凭证管理:负责换取并缓存 tenant_access_token(TAT)。"""

    # 换取 tenant_access_token 的官方接口
    TOKEN_URL = "https://open.feishu.cn/open-apis/auth/v3/tenant_access_token/internal"

    # 获取「我的空间(个人云空间)根目录」元信息的官方接口
    ROOT_FOLDER_URL = "https://open.feishu.cn/open-apis/drive/explorer/v2/root_folder/meta"

    def __init__(self, app_id: str, app_secret: str):
        self.app_id = app_id
        self.app_secret = app_secret
        self._tat: str | None = None   # 内存缓存,避免重复请求

    def get_root_folder_token(self) -> str:
        """获取个人云空间根目录的 folder_token。

        通过飞书「获取我的空间根目录元信息」接口拿到,返回值形如 fldcnxxx。
        需要应用具备访问你个人空间的权限(详见飞书 FAQ:需给应用加机器人
        能力并把文件夹分享给含该机器人的群)。失败时抛出异常,由上层处理。
        """
        tat = self.get_token()
        resp = requests.get(
            self.ROOT_FOLDER_URL,
            headers={
                "Authorization": f"Bearer {tat}",
                "Content-Type": "application/json; charset=utf-8",
            },
            timeout=30,
        )
        resp.raise_for_status()
        data = resp.json()
        if data.get("code") != 0:
            raise RuntimeError(f"获取根目录 token 失败: {data}")
        return data["data"]["token"]

    def get_token(self) -> str:
        """返回 tenant_access_token(带内存缓存)。

        首次调用会请求飞书接口换取;之后直接复用缓存的 token。
        生产环境建议记录 expire 并提前刷新,此处为示例做了简化。
        """
        if self._tat:
            return self._tat

        if not self.app_id or not self.app_secret:
            raise RuntimeError(
                "未填写飞书 App ID / App Secret。请在 Config 类中填入,"
                "获取路径:飞书开放平台 -> 你的应用 -> 凭证与基础信息。"
            )

        resp = requests.post(
            self.TOKEN_URL,
            json={"app_id": self.app_id, "app_secret": self.app_secret},
            timeout=30,
        )
        resp.raise_for_status()
        data = resp.json()
        if data.get("code") != 0:
            raise RuntimeError(f"换取 tenant_access_token 失败: {data}")

        self._tat = data["tenant_access_token"]
        return self._tat


# ============================================================================
# 第 2.5 层:OAuth 用户授权(UAT)
# 飞书 MCP 支持两种身份凭证:
#   - TAT(tenant_access_token,应用身份, t- 开头):文档归「应用」所有
#   - UAT(user_access_token,  用户身份, u- 开头):文档归「你」个人所有
# 要让文档出现在你的个人空间、能被 search-doc 搜到,必须用 UAT。
# 本层负责完整的 OAuth 授权流程:生成授权链接 -> 本地回调接收 code
#   -> 用 code 换 UAT -> 刷新 -> 本地缓存复用。
# ============================================================================

class LarkOAuth:
    """飞书 OAuth 用户授权,负责获取/刷新/缓存 user_access_token(UAT)。"""

    # 授权页(浏览器打开后扫码授权)
    AUTH_URL = "https://open.feishu.cn/open-apis/authen/v1/authorize"
    # 用授权码 code 换取 user_access_token(飞书 v3 接口)
    TOKEN_URL = "https://accounts.feishu.cn/oauth/v3/token"

    def __init__(self, app_id: str, app_secret: str, redirect_uri: str,
                 scope: str, port: int, cache_file: str):
        self.app_id = app_id
        self.app_secret = app_secret
        self.redirect_uri = redirect_uri
        self.scope = scope
        self.port = port
        self.cache_file = cache_file
        self._uat: str | None = None

    # ------------------------------------------------------------------
    # 生成授权链接(拼上 app_id、redirect_uri、scope、state)
    # ------------------------------------------------------------------
    def build_auth_url(self, state: str = "feishu_mcp") -> str:
        from urllib.parse import urlencode
        params = urlencode({
            "app_id": self.app_id,
            "redirect_uri": self.redirect_uri,
            "scope": self.scope,
            "state": state,
        })
        return f"{self.AUTH_URL}?{params}"

    # ------------------------------------------------------------------
    # 本地回调服务:监听 /callback,截获飞书跳转回来的 code
    # ------------------------------------------------------------------
    def _wait_for_code(self, timeout: int = 300) -> str:
        from http.server import BaseHTTPRequestHandler, HTTPServer

        captured = {}

        class Handler(BaseHTTPRequestHandler):
            def do_GET(self):
                from urllib.parse import urlparse, parse_qs
                q = parse_qs(urlparse(self.path).query)
                if self.path.startswith("/callback"):
                    captured["code"] = q.get("code", [""])[0]
                    captured["state"] = q.get("state", [""])[0]
                    # 返回一个友好页面,提示可关闭浏览器
                    body = (
                        "<html><body style='font-family:sans-serif;text-align:center;"
                        "padding-top:80px'>"
                        "<h2>授权成功 ✅</h2>"
                        "<p>可以关闭这个页面,回到命令行继续。</p>"
                        "</body></html>"
                    ).encode("utf-8")
                    self.send_response(200)
                    self.send_header("Content-Type", "text/html; charset=utf-8")
                    self.send_header("Content-Length", str(len(body)))
                    self.end_headers()
                    self.wfile.write(body)
                else:
                    self.send_response(404)
                    self.end_headers()
                # 拿到 code 后,关闭服务器
                if "code" in captured and captured["code"]:
                    import threading
                    threading.Thread(target=self.server.shutdown, daemon=True).start()

            def log_message(self, *args):
                pass  # 静默,不打印每次请求

        server = HTTPServer(("127.0.0.1", self.port), Handler)
        server.timeout = timeout
        # 阻塞直到收到回调并 shutdown
        server.handle_request()
        while "code" not in captured:
            server.handle_request()
        server.server_close()
        return captured["code"]

    # ------------------------------------------------------------------
    # 用 code 换取 user_access_token
    # ------------------------------------------------------------------
    def _exchange_code(self, code: str) -> dict:
        resp = requests.post(
            self.TOKEN_URL,
            data={
                "grant_type": "authorization_code",
                "client_id": self.app_id,
                "client_secret": self.app_secret,
                "code": code,
                "redirect_uri": self.redirect_uri,
            },
            headers={"Content-Type": "application/x-www-form-urlencoded"},
            timeout=30,
        )
        data = resp.json()
        # 飞书 v3 接口:成功时 token 字段平铺在顶层(code==0),失败时返回 error 字段
        if "access_token" not in data:
            raise RuntimeError(f"换取 user_access_token 失败: {data}")
        return data  # 顶层即含 access_token / refresh_token / expires_in

    # ------------------------------------------------------------------
    # 用 refresh_token 刷新 user_access_token
    # ------------------------------------------------------------------
    def _refresh(self, refresh_token: str) -> dict:
        resp = requests.post(
            self.TOKEN_URL,
            data={
                "grant_type": "refresh_token",
                "client_id": self.app_id,
                "client_secret": self.app_secret,
                "refresh_token": refresh_token,
            },
            headers={"Content-Type": "application/x-www-form-urlencoded"},
            timeout=30,
        )
        data = resp.json()
        if "access_token" not in data:
            raise RuntimeError(f"刷新 user_access_token 失败: {data}")
        return data

    # ------------------------------------------------------------------
    # 对外:完整授权流程(首次调用)
    # ------------------------------------------------------------------
    def authorize(self) -> str:
        """走一遍授权流程,返回 user_access_token(UAT)。"""
        url = self.build_auth_url()
        print("=" * 60)
        print("请在浏览器打开下面的授权链接,并扫码授权你的飞书账号:")
        print()
        print("  " + url)
        print()
        print("授权完成后,飞书会跳转回本地回调,程序会自动捕获授权码。")
        print("=" * 60)

        # 自动尝试用默认浏览器打开
        try:
            import webbrowser
            webbrowser.open(url)
        except Exception:  # noqa: BLE001
            pass

        code = self._wait_for_code()
        if not code:
            raise RuntimeError("未捕获到授权码,请重试。")

        data = self._exchange_code(code)
        self._save_cache(data)
        self._uat = data["access_token"]
        print("[OAuth] 授权成功,已获取 user_access_token(UAT)并缓存。")
        return self._uat

    # ------------------------------------------------------------------
    # 对外:获取 UAT(优先缓存,过期则刷新)
    # ------------------------------------------------------------------
    def get_uat(self) -> str:
        """返回一个可用的 user_access_token。

        优先级:内存缓存 -> 本地文件缓存 -> 刷新 refresh_token -> 重新授权。
        """
        if self._uat:
            return self._uat

        cached = self._load_cache()
        if cached and cached.get("access_token"):
            self._uat = cached["access_token"]
            return self._uat

        # 有 refresh_token 则尝试刷新
        if cached and cached.get("refresh_token"):
            try:
                data = self._refresh(cached["refresh_token"])
                self._save_cache(data)
                self._uat = data["access_token"]
                return self._uat
            except Exception as e:  # noqa: BLE001
                print(f"[OAuth] 刷新 token 失败({e}),将重新授权。")

        # 都没有,则走完整授权
        return self.authorize()

    # ------------------------------------------------------------------
    # 本地缓存读写(UAT 存到 json 文件,避免每次扫码)
    # ------------------------------------------------------------------
    def _save_cache(self, data: dict):
        try:
            with open(self.cache_file, "w", encoding="utf-8") as f:
                json.dump(data, f, ensure_ascii=False, indent=2)
        except Exception as e:  # noqa: BLE001
            print(f"[OAuth] 缓存写入失败(不影响本次使用): {e}")

    def _load_cache(self) -> dict:
        try:
            with open(self.cache_file, "r", encoding="utf-8") as f:
                return json.load(f)
        except Exception:  # noqa: BLE001
            return {}


# ============================================================================
# 第 3 层:传输层(MCP Transport)
# 飞书 MCP 采用 Streamable HTTP + JSON-RPC 2.0 协议:
#   所有请求都 POST 到同一个 URL,通过 body 里的 "method" 区分动作:
#     initialize  —— 初始化握手
#     tools/list  —— 查询可用工具
#     tools/call  —— 调用具体工具
# 本层负责:拼装请求头(认证 + 工具白名单)、构造 JSON-RPC body、发送请求。
# ============================================================================

class LarkMCPClient:
    """飞书远程 MCP 客户端,封装底层 JSON-RPC 请求细节。

    支持两种认证身份,二选一:
      - uat 传入时,用 X-Lark-MCP-UAT(用户身份,文档归你个人);
      - 否则用 X-Lark-MCP-TAT(应用身份,文档归应用)。
    """

    def __init__(self, url: str, auth: LarkAuth, allowed_tools: str,
                 timeout: int = 60, uat: str | None = None):
        self.url = url
        self.auth = auth
        self.allowed_tools = allowed_tools
        self.timeout = timeout
        self.uat = uat                     # 用户身份凭证(u- 开头),可选
        self._request_id = 0               # JSON-RPC 请求自增 id
        self._session_id: str | None = None  # 若服务端返回会话 id 则记录(飞书当前无会话)

    # ------------------------------------------------------------------
    # 内部:构造统一的请求头
    # ------------------------------------------------------------------
    def _build_headers(self) -> dict:
        headers = {
            "Content-Type": "application/json",
            "Accept": "application/json, text/event-stream",
            "X-Lark-MCP-Allowed-Tools": self.allowed_tools,  # 工具白名单
        }
        if self.uat:
            # 用户身份:文档归用户个人所有
            headers["X-Lark-MCP-UAT"] = self.uat
        else:
            # 应用身份
            headers["X-Lark-MCP-TAT"] = self.auth.get_token()
        if self._session_id:
            headers["Mcp-Session-Id"] = self._session_id
        return headers

    # ------------------------------------------------------------------
    # 内部:发送一个 JSON-RPC 请求,返回 result 部分
    # ------------------------------------------------------------------
    def _rpc(self, method: str, params: dict | None = None) -> dict:
        self._request_id += 1
        body: dict = {
            "jsonrpc": "2.0",
            "id": self._request_id,
            "method": method,
        }
        if params is not None:
            body["params"] = params

        resp = requests.post(
            self.url, headers=self._build_headers(), json=body, timeout=self.timeout
        )

        # 若服务端返回会话 id,则记录并用于后续请求
        sid = resp.headers.get("Mcp-Session-Id") or resp.headers.get("mcp-session-id")
        if sid:
            self._session_id = sid

        resp.raise_for_status()
        data = resp.json()
        if "error" in data:
            raise RuntimeError(f"飞书 MCP 返回错误: {data['error']}")
        return data.get("result", {})

    # ------------------------------------------------------------------
    # 对外:初始化握手(建立连接)
    # ------------------------------------------------------------------
    def initialize(self) -> dict:
        return self._rpc("initialize")

    # ------------------------------------------------------------------
    # 对外:获取可用工具列表(原始 JSON)
    # ------------------------------------------------------------------
    def list_tools(self) -> list[dict]:
        result = self._rpc("tools/list")
        return result.get("tools", [])

    # ------------------------------------------------------------------
    # 对外:调用某个工具
    # ------------------------------------------------------------------
    def call_tool(self, tool_name: str, arguments: dict) -> dict:
        return self._rpc("tools/call", {"name": tool_name, "arguments": arguments})


# ============================================================================
# 第 4 层:工具层(Tools)
# 把飞书 MCP 的每个工具「动态注册」成一个独立的 LangChain Tool。
# 这样大模型会直接调用 create-doc / fetch-doc 等真实工具名,
# 参数也更干净,避免了「用一个万能工具再传 tool_name」那种易错写法。
# ============================================================================

class ToolRegistry:
    """负责把飞书 MCP 工具转换为 LangChain 认识的 Tool 列表。"""

    def __init__(self, client: LarkMCPClient, default_folder_token: str | None = None):
        self.client = client
        # 默认创建位置:若指定了文件夹 token,则 create-doc 会自动带上它
        self.default_folder_token = default_folder_token

    def build(self) -> list:
        """读取飞书 tools/list,为每个工具生成一个 LangChain Tool。

        关键:飞书返回的每个工具都带 inputSchema(定义参数名/类型/必填)。
        这里把它转换成 Pydantic 模型作为 args_schema,这样模型才能
        「看到」真实的参数(如 create-doc 的 title / markdown),并正确传递,
        避免之前参数丢失导致标题变成 "Untitled Document" 的问题。
        """
        raw_tools = self.client.list_tools()
        langchain_tools = []

        for raw in raw_tools:
            name = raw.get("name")
            description = raw.get("description", "") or name
            input_schema = raw.get("inputSchema") or {}

            # 根据飞书 inputSchema 动态生成 Pydantic 模型,作为参数约束
            args_model = self._build_args_model(name, input_schema)

            # 注意闭包陷阱:用默认参数把 name 固定住,避免循环变量被覆盖
            def _call(_tool_name=name, **kwargs):
                return self._invoke(_tool_name, kwargs)

            t = StructuredTool.from_function(
                func=_call,
                name=name,
                description=description,
                args_schema=args_model,
            )
            langchain_tools.append(t)

        print(f"[工具层] 已注册 {len(langchain_tools)} 个飞书工具: "
              f"{[t.name for t in langchain_tools]}")

        # 调试:打印每个工具解析出的参数名,确认 title 等字段没丢
        for t in langchain_tools:
            if t.args_schema is not None:
                field_names = list(t.args_schema.model_fields.keys())
                print(f"    - {t.name}: 参数 {field_names}")
        return langchain_tools

    @staticmethod
    def _build_args_model(tool_name: str, input_schema: dict):
        """把飞书 inputSchema 转成 Pydantic 模型。

        inputSchema 形如:
            {"type": "object", "properties": {...}, "required": [...]}
        每个 property 有 "type" / "description" 等字段。
        这里做一次轻量映射,把常见 JSON 类型转成 Python 类型;
        无法判定的字段统一用 Optional[str] 兜底,避免注册失败。
        """
        properties = input_schema.get("properties") or {}
        required = set(input_schema.get("required") or [])

        # JSON 类型 -> Python 类型 的映射
        type_map = {
            "string": str,
            "integer": int,
            "number": float,
            "boolean": bool,
        }

        fields: dict = {}
        for prop_name, prop_schema in properties.items():
            prop_type = prop_schema.get("type", "string") if isinstance(prop_schema, dict) else "string"
            desc = prop_schema.get("description", "") if isinstance(prop_schema, dict) else ""
            py_type = type_map.get(prop_type, str)

            # 必填字段用具体类型;选填字段用 Optional 类型,默认 None
            if prop_name in required:
                fields[prop_name] = (py_type, Field(description=desc))
            else:
                from typing import Optional
                fields[prop_name] = (Optional[py_type], Field(default=None, description=desc))

        # 若飞书没给 schema(极少见),退回一个「任意 kwargs」的宽松模型
        if not fields:
            from typing import Optional
            return create_model(
                f"{tool_name}_args",
                __base__=None,
                kwargs=(Optional[dict], Field(default=None)),
            )

        # 用 create_model 动态生成一个合法的 Pydantic 模型
        return create_model(f"{tool_name}_args", **fields)

    def _invoke(self, tool_name: str, arguments: dict) -> str:
        """真正调用飞书 MCP 工具,并把结果转成字符串返回给模型。"""
        try:
            # create-doc 默认注入 folder_token,让文档落到指定空间
            if tool_name == "create-doc" and self.default_folder_token:
                arguments.setdefault("folder_token", self.default_folder_token)

            # 过滤掉值为 None 的选填参数,避免把 null 传给飞书
            arguments = {k: v for k, v in arguments.items() if v is not None}

            result = self.client.call_tool(tool_name, arguments)
            return json.dumps(result, ensure_ascii=False)
        except Exception as e:  # noqa: BLE001 —— 工具异常不中断对话,回传给模型
            return f"调用飞书 MCP 工具 {tool_name} 失败: {e}"


# ============================================================================
# 第 5 层:模型层(Agent)
# 组装 DeepSeek 大模型,并绑定飞书工具,让它具备「调用工具」的能力。
# ============================================================================

class AgentBuilder:
    """组装大模型 + 工具,输出一个可对话的模型实例。"""

    def __init__(self, config: Config):
        self.config = config

    def build(self, tools: list):
        if not self.config.DEEPSEEK_API_KEY:
            raise RuntimeError("未填写 DEEPSEEK_API_KEY,请在 Config 类中填入。")

        # ChatOpenAI 兼容 OpenAI 协议,DeepSeek 官方接口也走这套,只需改 base_url
        llm = ChatOpenAI(
            model=self.config.DEEPSEEK_MODEL,
            api_key=self.config.DEEPSEEK_API_KEY,
            base_url=self.config.DEEPSEEK_BASE_URL,
            temperature=self.config.TEMPERATURE,
        )

        # bind_tools 让模型在需要时自动产出 tool_calls
        return llm.bind_tools(tools)


# ============================================================================
# 第 6 层:对话层(Chat)
# 命令行交互 + ReAct 循环(推理 -> 行动 -> 观察 -> 再推理)。
# 维护跨轮次的对话历史,让模型记住上下文。
# ============================================================================

class ChatLoop:
    """命令行对话主循环,处理用户输入与工具调用。"""

    def __init__(self, llm_with_tools, tool_map: dict):
        self.llm_with_tools = llm_with_tools
        self.tool_map = tool_map
        self.messages: list = []   # 跨轮次累积的完整对话历史

    def _print_banner(self):
        print("=" * 60)
        print("飞书 MCP + DeepSeek 助手已就绪。你可以用自然语言操作,例如:")
        print("  - 帮我创建一个标题为「周报」的云文档,内容是……")
        print("  - 读一下这个文档: <文档链接>")
        print("  - 搜索一下我的飞书文档里关于 XXX 的内容")
        print("  - 更新这篇文档,追加一段总结")
        print("输入 quit / exit 退出。")
        print("=" * 60)

    def run(self):
        self._print_banner()

        while True:
            user_input = input("\n你 > ").strip()
            if user_input.lower() in ("quit", "exit", "q"):
                print("再见!")
                break
            if not user_input:
                continue

            # 1) 追加用户消息,调用模型(可能返回 tool_calls)
            self.messages.append({"role": "user", "content": user_input})
            resp = self.llm_with_tools.invoke(self.messages)

            # 2) 只要模型还想调工具,就执行工具并把结果喂回去(ReAct 循环)
            while resp.tool_calls:
                self.messages.append(resp)   # 记录 assistant 的 tool_calls 消息
                for tc in resp.tool_calls:
                    self._handle_tool_call(tc)
                resp = self.llm_with_tools.invoke(self.messages)

            # 3) 记录最终回复并输出
            self.messages.append(resp)
            print(f"\n助手 > {resp.content}")

    def _handle_tool_call(self, tc: dict):
        """执行单个工具调用,并把结果追加进对话历史。"""
        tool_name = tc["name"]
        args = tc["args"]
        print(f"\n[调用工具] {tool_name} 参数: {json.dumps(args, ensure_ascii=False)}")

        # 按工具名找到对应 Tool 执行;找不到则回传错误信息
        tool = self.tool_map.get(tool_name)
        if tool is None:
            result = f"未找到工具 {tool_name}"
        else:
            result = tool.invoke(args)

        print(f"[工具结果] {str(result)[:200]}{'...' if len(str(result)) > 200 else ''}")

        # 以 role=tool 的形式回填,模型据此继续推理
        self.messages.append(
            {
                "role": "tool",
                "tool_call_id": tc["id"],
                "name": tool_name,
                "content": str(result),
            }
        )


# ============================================================================
# 程序入口:按依赖顺序组装各层,然后启动对话循环。
# ============================================================================

def main():
    import sys
    config = Config()

    # 认证层(应用身份 TAT,仍用于换 token 等底层操作)
    auth = LarkAuth(config.LARK_APP_ID, config.LARK_APP_SECRET)

    # 用户身份 UAT(OAuth 授权)—— 让文档归你个人所有
    oauth = LarkOAuth(
        app_id=config.LARK_APP_ID,
        app_secret=config.LARK_APP_SECRET,
        redirect_uri=config.OAUTH_REDIRECT_URI,
        scope=config.OAUTH_SCOPE,
        port=config.OAUTH_PORT,
        cache_file=config.UAT_CACHE_FILE,
    )

    # 命令行:python feishu_main.py --auth  单独走一次授权流程
    if "--auth" in sys.argv:
        uat = oauth.authorize()
        print(f"\n授权完成,user_access_token 已缓存到 {config.UAT_CACHE_FILE}")
        print("之后直接运行 python feishu_main.py 即可自动复用,无需再次扫码。")
        return

    # 获取 UAT(优先缓存复用,过期自动刷新,都没有才重新授权)
    print("[认证] 获取用户身份凭证 UAT ...")
    try:
        uat = oauth.get_uat()
        print("[认证] 已取得用户身份 UAT,文档将归你个人所有。")
    except Exception as e:  # noqa: BLE001
        print(f"[认证] 获取 UAT 失败: {e}")
        print("        可以先用命令 python feishu_main.py --auth 完成授权。")
        uat = None

    # 传输层(优先用 UAT;拿不到则退回 TAT)
    client = LarkMCPClient(
        url=config.LARK_MCP_URL,
        auth=auth,
        allowed_tools=config.ALLOWED_TOOLS,
        timeout=config.HTTP_TIMEOUT,
        uat=uat,
    )
    client.initialize()   # 初始化握手

    # 确定「默认创建位置」的 folder_token(走 UAT 后通常不需要,保留开关)
    default_folder_token = None
    if config.MANUAL_FOLDER_TOKEN:
        default_folder_token = config.MANUAL_FOLDER_TOKEN
        print(f"[创建位置] 使用手动指定的文件夹 token: {default_folder_token}")
    elif config.AUTO_ROOT_FOLDER:
        try:
            default_folder_token = auth.get_root_folder_token()
            print(f"[创建位置] 已获取个人空间根目录 token: {default_folder_token}")
        except Exception as e:  # noqa: BLE001
            print(f"[创建位置] 自动获取根目录 token 失败: {e}")
            default_folder_token = None

    # 工具层
    registry = ToolRegistry(client, default_folder_token=default_folder_token)
    tools = registry.build()
    tool_map = {t.name: t for t in tools}

    # 模型层
    llm_with_tools = AgentBuilder(config).build(tools)

    # 对话层
    ChatLoop(llm_with_tools, tool_map).run()


if __name__ == "__main__":
    main()
