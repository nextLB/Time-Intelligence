# 运行原理与维护

## 模块边界

~~~mermaid
flowchart LR
  UI[管理页] --> API[admin.py]
  API --> M[manager.py]
  M --> I[ingest 解析 / 清洗 / 切块]
  I --> E[BGE small zh]
  E --> V[(Milvus 备用集合)]
  V --> C{核对向量与原件}
  C -->|成功| A[切换活动版本]
  C -->|失败| B[保留旧版本]
  Q[测试页或 HTTP 调用] --> S[service / business]
  A --> S
  S --> H[向量召回 + BM25 + RRF]
  H --> R[BGE reranker base]
  R --> T[证据和引用]
  T -.主动开启.-> L[模型生成]
~~~

从项目根目录运行 start.ps1 启动 app/server.py 单实例。app/config.yaml 记录切块、召回和精排参数。运行数据通过 manager.py 在 runtime/ 生成。示例数据只在没有 runtime/active.json 时导入，之后请用管理后台更新。

## 设计取舍

- 切块时保留标题、章节和表头，限制长表格占用的输入长度。跨页续表由规则判断，仍需检查表头错位、合并单元格、断行和扫描结果。Excel 引用工作表行，PPT 引用幻灯片，Markdown 引用块起始行。旧版 PPT 仅支持部分文本记录，图片、图表和备注覆盖有限。
- 早期实验说明，增加候选或修改切块不保证首位命中改善。当前稠密和关键词检索各召回 50，融合后保留各路前 4 的候选保护，精排池目标为 20。模型分别执行 512 维编码和候选精排。
- 业务层使用型号、文档标题、保修与保养意图、条款词等规则。FC、FlyCart、T 系列识别和中文标题约定具有领域限制。跨型号查询按子问题分配证据，资料不足可拒答或追问。规则不能保证识别所有无答案问题。新领域请先试通用检索。
- 示例评测检查证据和状态，不测试生成答案的事实正确性。旧库的历史评测基于不同资料，不与本 Demo 分数合并。

## 文档生命周期

1. 只上传可信文件。支持 PDF、DOCX、CSV、TXT、XLS、XLSX、PPT、PPTX、MD、Markdown。一次最多 20 份，请求总量不超过 128 MiB。重复、空文件或解析失败可能取消整批。
2. 更新沿用原路径和扩展名。每次只运行一个写任务。未变化的原件可能通过 NTFS 硬链接复用，不得直接修改 runtime/versions 中的文件。新版本复用已有分块和向量，首次填充备用集合可能需要全量同步。
3. ti_demo_a / ti_demo_b 在独立 Milvus 中轮换发布。active.json 标记生效版本。删除只影响新生效版本，历史副本和备份仍可能保存原件。失败版本也可能占用磁盘。
4. 重要变更前创建备份。runtime/backups 下 ZIP 和同名 JSON 一起保存，包含知识库数据，不含模型、程序和 Docker。恢复会切换整库，仅使用本机登记的可信备份。runtime/jobs 下为任务记录。不要将运行目录或用户上传资料加入版本控制。

## API 与未来 Agent 接入

服务仅供本机演示，没有配置多用户权限。设置服务令牌后，请求头使用 Authorization: Bearer 加令牌。示例客户端位于 examples/search.py。上级 Agent 未注册或调用该服务。

| 接口 | 用途 |
|---|---|
| GET /health/ready | 就绪和文档、分块、章节统计 |
| GET /v1/docs | 文档目录，可用 kind、category_prefix 筛选 |
| POST /v1/search | 通用混合检索 |
| POST /v1/business/search | 业务查询和拒答、追问 |
| POST /v1/fetch | 按 chunk_ids 或文档和章节读取上下文 |

~~~json
{"query":"FC901的最大轴距是多少？","top_k":4,"filters":{"kind":"xlsx"},"use_cache":false}
~~~

未来 Agent 先检查服务就绪，再调用业务查询。遇到 clarify 追问，abstain 表示证据不足，不进入结论生成。retrieved 仅表示取得候选。检查 hits 中的 text 和 citation.source、page_label、location，必要时再 fetch。请求失败应区分服务不可用与没有证据。管理接口不应作为 Agent 的默认工具。

