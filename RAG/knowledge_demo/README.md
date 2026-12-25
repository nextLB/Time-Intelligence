# 林舟 · 本地 RAG Demo

在 Windows 上独立运行知识库后台和证据检索页。无须启动 Agent，无须 API Key。首次启动导入 11 份虚构训练资料，包含 PDF、DOCX、XLSX、Markdown、PPTX、CSV 和 TXT。林舟 FC901、FC902 以及所有参数和操作条款仅用于软件演示。

## 目录

| 位置 | 用途 |
|---|---|
| app/ | 服务、入库、检索、配置和 web 页面 |
| scripts/ | 模型准备、依赖版本锁定和停止数据库 |
| examples/ | 示例文档、测试题与 Python 调用示例 |
| evaluation/ | 自动化评测及结果说明 |
| docs/ | 架构说明与页面截图 |
| runtime/ | 本地模型、知识库版本、任务与备份，Git 忽略 |
| .venv/ | 独立 Python 环境，Git 忽略 |

## 方式一　WSL 运行数据库，Windows 运行 Python

适合已在 WSL 配好 Docker Engine 和 Docker Compose v2 的同事。Windows 无需安装 Docker 命令。以下路径按仓库位于 D:\Agent\Time-Intelligence 举例。两端使用同一份代码，方式一和方式二只选一种。

**WSL 终端**　进入仓库中的 Demo 目录，直接使用自带的 compose.yaml。若未使用默认 Docker 上下文，先确认当前上下文指向本机目标引擎。

~~~bash
cd /mnt/d/Agent/Time-Intelligence/RAG/knowledge_demo
docker compose up -d --wait
docker compose ps
~~~

**Windows PowerShell**　确认 TcpTestSucceeded 为 True 后继续。首次安装使用 Python 3.13 x64，依赖和模型已准备好可跳过 setup。

~~~powershell
cd D:\Agent\Time-Intelligence\RAG\knowledge_demo
Test-NetConnection 127.0.0.1 -Port 29531
.\setup.ps1 -SkipDocker
.\start.ps1 -Cpu -SkipDocker
~~~

也可完全不用 PowerShell 脚本。以下 Windows 命令替代上面的 setup 和 start。模型首次使用前需单独准备一次，后续只运行最后一条。

~~~powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt -c scripts/requirements-win-py313.lock
.\.venv\Scripts\python.exe -X utf8 scripts/models.py
.\.venv\Scripts\python.exe -B -X utf8 app/server.py
~~~

Windows 找不到 docker 命令时，两个脚本自动切换到外部数据库模式。安装了 Windows Docker CLI 但使用 WSL 引擎时，请显式加 -SkipDocker。Windows 只连接 127.0.0.1:29531，使用 ti_demo_a 和 ti_demo_b 专属集合。不要把业务数据库映射到这个端口。连接失败时检查 WSL 的本机端口转发、端口占用和容器状态。无需开放公网端口。

关闭时先等入库任务结束，在 Windows 服务窗口按 Ctrl+C，再到 WSL 的同一目录执行 docker compose stop。不要使用 Windows 的停止脚本管理 WSL 独立引擎。

## 方式二　Windows Docker Desktop

准备 Windows x64、Python 3.13 x64、Docker Desktop（Linux 容器，启用 Compose v2 或更新版本），建议使用较短的本地 NTFS 路径。首次安装需联网取得 Python 包、容器镜像和模型。两份模型权重合计约 1.2 GB。使用 CPU 即可，速度随硬件而异。

从仓库根目录打开 PowerShell，执行以下命令。

~~~powershell
cd .\RAG\knowledge_demo
.\setup.ps1
.\start.ps1 -Cpu
~~~

已有环境只需最后一行。若系统限制脚本执行，请按团队的 PowerShell 策略运行。setup 创建本目录专用 .venv，安装依赖并启动独立数据库。start 首次运行自动建库，以后按 runtime/active.json 加载最近一次发布。等待 Application startup complete 后访问页面。

- [文档管理](http://127.0.0.1:18104/)　查看资料、按格式筛选、上传、更新、删除、查看进度和创建备份。
- [检索测试](http://127.0.0.1:18104/test)　保持大模型开关关闭，先检查原文和引用。切换到业务检索后尝试下表的问题。
- [服务状态](http://127.0.0.1:18104/health/ready) 和 [API 文档](http://127.0.0.1:18104/docs)。

| 试问 | 应看到的证据或行为 |
|---|---|
| FC901和FC902的电池保修多久？ | 两份产品介绍，分别为 12 个月或 300 次循环、24 个月或 600 次循环，以先到者为准 |
| FC901电机保养周期是多久？ | 保养手册，每 50 小时检修 |
| FC902的最大轴距是多少？ | 技术参数工作表，1760 毫米 |
| FC901雷电时允许出勤吗？ | 模拟训练安全指南里的琥珀标记条款 |
| 电池保修多久？ | 询问型号 |
| FC901今天还有多少库存？ | 静态文档无法核实库存 |

另开 PowerShell，进入本目录运行以下命令。评测只读本地检索接口，建议在修改演示库前运行。

~~~powershell
.\.venv\Scripts\python.exe -X utf8 examples\search.py "FC901和FC902的电池保修多久？"
.\.venv\Scripts\python.exe -X utf8 evaluation\evaluate.py
~~~

使用方式二时，结束前确认后台任务已完成，在启动窗口按 Ctrl+C，再运行 .\scripts\stop.ps1 停止本项目的三个数据库容器。数据卷保留。不要删除正在使用的版本目录。

## 部署选项

- 默认通过 Hugging Face 下载 [BAAI/bge-small-zh-v1.5](https://huggingface.co/BAAI/bge-small-zh-v1.5) 和 [BAAI/bge-reranker-base](https://huggingface.co/BAAI/bge-reranker-base)。模型未随源码分发。也可运行 .\setup.ps1 -OfflineModels "E:\model-cache"，目录下需有 embed 和 rerank 两个子目录，文件要求见 scripts/models.py。此参数仅替代模型下载。
- 用 -Python 指定创建虚拟环境的解释器。安装支持 CUDA 的 PyTorch 且硬件可用时，省略 -Cpu 自动选用 GPU。不要在同一个已建库目录中切换模型权重。
- 仅监听本机，演示端口固定为 18104，数据库端口 29531，Compose 项目 ti-rag-demo。不要指向其他知识库或同时运行两份本 Demo。若需要令牌，在启动前设置 RAG_SERVICE_TOKEN，客户端同样设置。勿在仓库保存密钥。
- 模型生成默认关闭。开启远程大模型时会发送问题及命中资料，可能收费。请只用获准发送的内容。无需模型生成即可完成评测。
- 如无法启动，先执行 docker compose -p ti-rag-demo -f compose.yaml ps 和 docker compose -p ti-rag-demo -f compose.yaml logs --tail 40 milvus，检查 Docker、端口及磁盘。模型缺失时重新执行 setup。首次发布失败时先查看控制台错误再重启。

## 进一步阅读

[原理、接口与维护](docs/design.md) · [演示评测记录](evaluation/README.md) · [测试题](examples/cases.json)

本目录独立于上级 Agent 的依赖和启动脚本。复制时只使用 Git 可见的源文件和样例，勿打包整个已运行的文件夹。模型、虚拟环境、上传文件、备份和索引均由本目录的 .gitignore 排除。


## 实际界面

![文档管理与样例清单](docs/library.png)

![跨型号检索的两份保修证据](docs/search.png)
