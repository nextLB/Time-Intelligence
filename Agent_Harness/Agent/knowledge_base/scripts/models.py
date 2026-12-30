"""仅下载权重、分词器和配置文件，也可从离线模型目录复制。"""
import argparse
import hashlib
import shutil
import sys
from pathlib import Path

# 独立执行安装脚本时，先将知识库路径加入模块搜索路径。
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'app'))
from kb_paths import MODELS

# 固定模型仓库版本和权重摘要，在线下载与离线复制使用同一校验标准。
PINS = {
    "embed": ("7999e1d3359715c523056ef9478215996d62a620",
              "354763b9b1357bc9c44f62c6be2276321081ed2567773608c0d0785b61d5a026"),
    "rerank": ("2cfc18c9415c912f9d8155881c133215df768a70",
               "ced967c45fd1902eb92716c9ceeca7c95a936770ea9db611f5a841b926e33fbd"),
}

FILES = ('config.json', 'model.safetensors', 'tokenizer_config.json',
         'tokenizer.json', 'special_tokens_map.json')
parser = argparse.ArgumentParser()
parser.add_argument('--offline', type=Path, help='Directory containing embed/ and rerank/')
args = parser.parse_args()
for name, repo, extra in [('embed','BAAI/bge-small-zh-v1.5','vocab.txt'),
                          ('rerank','BAAI/bge-reranker-base','sentencepiece.bpe.model')]:
    target = MODELS/name
    target.mkdir(parents=True, exist_ok=True)
    required = [*FILES, extra]
    if args.offline:
        for filename in required:
            source = args.offline/name/filename
            if source.resolve() != (target/filename).resolve():
                shutil.copyfile(source, target/filename)
    elif not all((target/f).is_file() for f in required):
        # 仅缺少模型文件且允许在线下载时才需要下载组件，离线安装不依赖它。
        from huggingface_hub import snapshot_download
        snapshot_download(repo, revision=PINS[name][0], local_dir=target, allow_patterns=required)
    for filename in required:
        if not (target/filename).is_file() or not (target/filename).stat().st_size:
            raise RuntimeError(f'Missing model file: {name}/{filename}')
    with (target/'model.safetensors').open('rb') as f:
        if hashlib.file_digest(f,'sha256').hexdigest() != PINS[name][1]:
            raise RuntimeError(f'Unexpected weights for {repo}. Check the model cache.')
    print('Ready:',repo)
