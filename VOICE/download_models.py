import os
import sys
import tarfile
import requests
from tqdm import tqdm

SAVE_DIR = r"D:\Agent\Datasets\VOICE\Models"

MODELS = [
    # —— ASR ——
    {
        "name": "Qwen3-ASR-0.6B (ASR)",
        "url": "https://github.com/k2-fsa/sherpa-onnx/releases/download/asr-models/sherpa-onnx-qwen3-asr-0.6B-int8-2026-03-25.tar.bz2",
        "archive_name": "sherpa-onnx-qwen3-asr-0.6B-int8-2026-03-25.tar.bz2",
        "extracted_dir": "sherpa-onnx-qwen3-asr-0.6B-int8-2026-03-25",
    },
    # —— TTS：VITS MeloTTS 中英混合（44.1kHz，单说话人，无需声码器）——
    {
        "name": "vits-melo-tts-zh_en (TTS 中英混合)",
        "url": "https://github.com/k2-fsa/sherpa-onnx/releases/download/tts-models/vits-melo-tts-zh_en.tar.bz2",
        "archive_name": "vits-melo-tts-zh_en.tar.bz2",
        "extracted_dir": "vits-melo-tts-zh_en",
    },
]


def extract_tar(archive_path, save_dir):
    with tarfile.open(archive_path, "r:bz2") as tar:
        try:
            tar.extractall(path=save_dir, filter="data")
        except TypeError:
            tar.extractall(path=save_dir)


def download_with_resume(url, archive_path, desc):
    head = requests.head(url, allow_redirects=True, timeout=30)
    total_size = int(head.headers.get("content-length", 0))
    resume_pos = os.path.getsize(archive_path) if os.path.exists(archive_path) else 0

    if total_size > 0 and resume_pos == total_size:
        print(f"   ✅ 已完整下载过，跳过 ({total_size / 1024 / 1024:.1f} MB)")
        return

    if resume_pos > 0:
        print(f"   ♻ 从 {resume_pos / 1024 / 1024:.1f} MB 处续传")
        headers = {"Range": f"bytes={resume_pos}-"}
        mode = "ab"
    else:
        headers = {}
        mode = "wb"

    response = requests.get(url, headers=headers, stream=True, timeout=30)
    response.raise_for_status()

    if resume_pos > 0 and response.status_code != 206:
        print("   ⚠ 服务器不支持断点续传，重新开始")
        resume_pos = 0
        mode = "wb"

    remaining = total_size - resume_pos if total_size > 0 else 0
    with open(archive_path, mode) as f, tqdm(
        desc=desc, total=remaining if remaining > 0 else None,
        unit="iB", unit_scale=True, initial=resume_pos,
    ) as bar:
        for chunk in response.iter_content(chunk_size=64 * 1024):
            if chunk:
                f.write(chunk)
                bar.update(len(chunk))


def process_model(model):
    print(f"\n{'=' * 70}")
    print(f"📦 {model['name']}")
    print(f"{'=' * 70}")

    archive_path = os.path.join(SAVE_DIR, model["archive_name"])
    extracted_path = os.path.join(SAVE_DIR, model["extracted_dir"]) if model["extracted_dir"] else None

    if extracted_path and os.path.isdir(extracted_path) and os.listdir(extracted_path):
        print(f"   ✅ 已存在，跳过: {extracted_path}")
        return extracted_path

    if not extracted_path and os.path.isfile(archive_path):
        print(f"   ✅ 文件已存在，跳过: {archive_path}")
        return archive_path

    print(f"   📥 {model['url']}")
    try:
        download_with_resume(model["url"], archive_path, model["archive_name"])
    except Exception as e:
        print(f"   ❌ 下载失败: {e}")
        return None

    if model["extracted_dir"]:
        print(f"   📂 解压中...")
        try:
            extract_tar(archive_path, SAVE_DIR)
            print(f"   ✅ 解压完成: {extracted_path}")
        except Exception as e:
            print(f"   ❌ 解压失败: {e}")
            return None
        return extracted_path
    else:
        print(f"   ✅ 单文件就绪: {archive_path}")
        return archive_path


def main():
    os.makedirs(SAVE_DIR, exist_ok=True)
    print(f"📁 {SAVE_DIR}  |  {len(MODELS)} 个条目\n")

    results = []
    for model in MODELS:
        path = process_model(model)
        results.append((model["name"], path))

    print(f"\n{'=' * 70}\n📋 汇总\n{'=' * 70}")
    for name, path in results:
        print(f"{'✅' if path else '❌'} {name}")
        if path:
            print(f"   {path}")

    failed = [n for n, p in results if not p]
    if failed:
        print(f"\n⚠ 失败: {', '.join(failed)}")
        sys.exit(1)
    else:
        print("\n🎉 全部就绪")
        for name, path in results:
            if "ASR" in name:
                print(f"   ASR_MODEL_DIR = r\"{path}\"")
            elif "TTS" in name:
                print(f"   TTS_MODEL_DIR = r\"{path}\"")


if __name__ == "__main__":
    main()
