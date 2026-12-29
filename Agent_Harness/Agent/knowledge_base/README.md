# Agent 知识库

服务单独运行，共用 Agent 的 Python 3.13 环境。Agent 的检索仍使用 Chroma。
请勿同时启动旧版 knowledge_demo，两者使用相同的 Milvus 集合。新版发布新版本后，旧版数据不会自动跟进，直接启动旧版可能覆盖索引。

## 启动

在 WSL 中切换到本目录（按实际仓库路径调整），使用原 Docker 引擎和原命名卷。

    cd /mnt/d/workspace/Time-Intelligence/Agent_Harness/Agent/knowledge_base
    docker compose up -d --wait
    docker compose ps

在 Windows PowerShell 中进入本目录。首次部署运行 setup，后续直接运行 start。

    conda activate Agent
    .\setup.ps1 -SkipDocker
    .\start.ps1 -Cpu -SkipDocker

Windows 本机管理 Docker 时去掉 -SkipDocker。可通过 -Python 指定 Agent 解释器绝对路径，首次安装也可以用 -OfflineModels 指向含 embed 和 rerank 的目录。
等待服务就绪后打开 http://127.0.0.1:18104/ ，文件夹同步使用 /sync，检索使用 /test。等待入库完成后用 Ctrl+C 停止服务。WSL 中使用 docker compose stop 保留数据卷。

## 数据

app/kb_paths.py 根据上级 config.py 的 DATASETS_ROOT 和 USE_SMALLEST_DATASETS 选择数据目录。
新版运行数据在 D:\Agent\Datasets\RAG\Milvus，使用 ti_demo_a/b。小数据使用仓库的 smallest_datasets/RAG/Milvus 和独立的 ti_demo_small_a/b，需要单独准备模型与资料。
Models 保存模型，Knowledge 保存版本和活动指针，Sync 保存同步队列，Jobs 保存任务，Backups 保存备份，Run 保存进程锁。
上级 RAG/Documents 可在同步页面按需登记，已有来源继续使用原路径。登记前检查测试文件和重复资料。不要直接修改 Knowledge 下的版本文件。
请从代码目录启动 Compose，数据目录下的旧部署文件和 volumes 保持独立。Milvus 使用 127.0.0.1:29531 和 ti-rag-demo 的 Docker 命名卷。不要将旧 Milvus 目录直接覆盖到这些卷上。
