# 本地 RAG 知识库

首次启动创建空库。通过文档管理上传文件，或在数据源同步中登记资料目录。检索不需要启动 Agent 或配置大模型密钥。

## 目录

| 位置 | 用途 |
|---|---|
| app/ | 服务、入库、检索、配置和 web 页面 |
| scripts/ | 模型准备、依赖版本锁定和停止数据库 |
| docs/ | 架构、接口与维护说明 |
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

已有环境只需最后一行。若系统限制脚本执行，请按团队的 PowerShell 策略运行。setup 创建本目录专用 .venv，安装依赖并启动独立数据库。start 首次运行创建空库，以后按 runtime/active.json 加载最近一次发布。等待 Application startup complete 后访问页面。

- [文档管理](http://127.0.0.1:18104/)　查看资料、按格式筛选、上传、更新、删除、查看进度和创建备份。
- [检索测试](http://127.0.0.1:18104/test)　用已入库资料核对证据、出处和上下文。
- [服务状态](http://127.0.0.1:18104/health/ready) 和 [API 文档](http://127.0.0.1:18104/docs)。

使用方式二时，结束前确认后台任务已完成，在启动窗口按 Ctrl+C，再运行 .\scripts\stop.ps1 停止本项目的三个数据库容器。数据卷保留。不要删除正在使用的版本目录。

## 部署选项

- 默认通过 Hugging Face 下载 [BAAI/bge-small-zh-v1.5](https://huggingface.co/BAAI/bge-small-zh-v1.5) 和 [BAAI/bge-reranker-base](https://huggingface.co/BAAI/bge-reranker-base)。模型未随源码分发。也可运行 .\setup.ps1 -OfflineModels "E:\model-cache"，目录下需有 embed 和 rerank 两个子目录，文件要求见 scripts/models.py。此参数仅替代模型下载。
- 用 -Python 指定创建虚拟环境的解释器。安装支持 CUDA 的 PyTorch 且硬件可用时，省略 -Cpu 自动选用 GPU。不要在同一个已建库目录中切换模型权重。
- 仅监听本机，演示端口固定为 18104，数据库端口 29531，Compose 项目 ti-rag-demo。不要指向其他知识库或同时运行两份本 Demo。若需要令牌，在启动前设置 RAG_SERVICE_TOKEN，客户端同样设置。勿在仓库保存密钥。
- 模型生成默认关闭。开启远程大模型时会发送问题及命中资料，可能收费。请只用获准发送的内容。无需模型生成即可完成评测。
- 如无法启动，先执行 docker compose -p ti-rag-demo -f compose.yaml ps 和 docker compose -p ti-rag-demo -f compose.yaml logs --tail 40 milvus，检查 Docker、端口及磁盘。模型缺失时重新执行 setup。首次发布失败时先查看控制台错误再重启。

## 文件夹批量入库与自动同步

启动方式与 WSL 部署保持不变。在 [数据源同步](http://127.0.0.1:18104/sync) 登记运行 Python 服务的 Windows 电脑上的独立资料目录，例如 D:\KnowledgeData\培训资料。只登记可信、本机可读的资料目录。服务会读取所有支持的文档及其子目录，不能将项目自身、磁盘根目录、用户主目录或重叠路径登记为数据源。不跟随目录链接，忽略点开头的文件、Office 临时文件和不支持的格式。不要把缓存、凭证或私密材料放在资料目录中。

1. **预览**　登记时默认关闭自动同步。点“扫描预览”查看 SHA256 差异、重复来源、缺失和文件头异常。预览不解析全文，不写入知识库。只有解析后才能发现正文太短等问题。
2. **手动同步**　点“开始入库”。按 50 个文件分组检查，单文件独立解析并保存进度，统一增量编码和发布。全量使用同一套原始文档、切块、向量核对逻辑。坏文件隔离，更新失败时保留旧文档，无有效变化不发布。报告按状态筛选、分页并可导出 JSON。路径按“同步/数据源名称/原相对路径”保留。本地单文件默认最大 512 MiB（app/config.yaml 中 folder_sync.max_file_mib，正整数，重启生效），网页上传整批请求仍限制为 128 MiB，入库相对路径最多 145 字符，建议短路径。
3. **自动同步**　勾选“定时同步”后保存。默认每 600 秒全量核对，开启“监听变化”后每 5 秒轮询大小和修改时间，稳定 30 秒才处理，避免读取复制中的文件。间隔和稳定时间可调。手动操作直接读取当前文件，文件复制完成后再提交。服务关闭期间不运行，重启后根据到期时间补扫。
4. **重试和恢复**　空文件、占位说明标为已跳过。超限、格式错误或无法解析标为待处理。定时扫描核对文件大小和哈希，内容变化后重新处理；可用“开始入库”手动复核未变化的待处理文件。只有临时读写、锁定或数据库连接等故障才自动排队重试，等待约 10、20、40 秒，最多三次。也可在任务结束后手动重试最近一次处理的失败项。暂停和取消在文件边界生效，发布阶段不可取消。继续或重启时重新核对源目录，复用同一任务内已完成且内容未变的解析结果。中断的编码或发布阶段重新构建。多个数据源共用一个写入通道，手动上传遇到占用时请等当前任务结束。
5. **删除与移动**　缺失文件仅报告，不自动删除；同来源原路径消失、同后缀且文件哈希一致时按移动处理。跨来源重复只保留已入库的内容。移除登记不删原件和已入库文档。要永久停止同步的文件，请先将它移出源目录，再从文档管理页删除，否则下次全量扫描可能重新入库。手动恢复旧备份前请关闭自动同步并结束待处理任务。

### 命令行

以下命令均通过已启动的 Demo 服务提交，不启动第二套写入程序。设置了 RAG_SERVICE_TOKEN 时请在本终端设置相同环境变量。

~~~powershell
$py = '.\.venv\Scripts\python.exe'
& $py scripts/sync.py add --name 培训 --source 'D:\KnowledgeData\培训资料'
& $py scripts/sync.py status
& $py scripts/sync.py scan 数据源ID
& $py scripts/sync.py run 数据源ID
& $py scripts/sync.py watch 数据源ID --interval 600 --stable 30
& $py scripts/sync.py off 数据源ID
& $py scripts/sync.py retry 数据源ID
& $py scripts/sync.py report 任务ID
& $py scripts/sync.py pause 任务ID
& $py scripts/sync.py resume 任务ID
& $py scripts/sync.py cancel 任务ID
& $py scripts/sync.py remove 数据源ID
~~~

扫描和入库命令返回任务 ID，使用 status 或 report 查看最终结果。

### 保存位置和限制

源目录只读。登记配置、稳定性记录、任务和报告在 runtime/sync/queue.sqlite3，解析检查点在 runtime/sync/任务ID 下，正常完成会清理。版本和向量仍由 runtime/versions 和 Milvus 管理。知识库备份不包含外部源目录、登记配置和任务队列；历史版本、报告、日志和失败副本可能持续占用磁盘。不要在运行中手工清理。页面展示最近 40 个任务并优先展示活跃任务。



## 进一步阅读

[架构、接口与维护](docs/design.md)
