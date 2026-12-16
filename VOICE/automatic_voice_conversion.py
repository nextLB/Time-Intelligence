"""
自动语音对话程序
流程：自动选择设备 → 终端确认开始录音 → 终端输入结束录音 → ASR 语音转文本
      → 文本保存到 txt → TTS 合成（自动加句首占位前缀）→ 播放

说明：各环节均以独立函数封装，便于移植、扩展和单独理解。
"""

import os
import sys
import time
import numpy as np
import sounddevice as sd
import soundfile as sf
import sherpa_onnx

# ═══════════════════════════════════════════════════════
# 全局配置区
# ═══════════════════════════════════════════════════════

# —— 模型路径 ——
ASR_MODEL_DIR = r"D:\Agent\Datasets\VOICE\Models\sherpa-onnx-qwen3-asr-0.6B-int8-2026-03-25"
TTS_MODEL_DIR = r"D:\Agent\Datasets\VOICE\Models\vits-melo-tts-zh_en"

# —— 线程数 ——
NUM_THREADS = 4

# —— 录音 ——
RECORD_TARGET_SR = 16000      # 录音目标采样率（ASR 需要 16kHz）
ASR_SAMPLE_RATE  = 16000      # ASR 采样率

# —— 设备 ——
# None = 自动检测并选择最优的真实物理设备（无需手动选）；
# 如需强制指定某个设备，填写 sounddevice 设备索引即可
INPUT_DEVICE  = None
OUTPUT_DEVICE = None

# 虚拟/映射设备关键词：自动选择时跳过（命中则视为非物理设备）
VIRTUAL_KEYWORDS = [
    "virtual", "todesk", "vb-audio", "voicemeeter", "cable", "loopback",
    "stereo mix", "混音", "声音映射器", "sound mapper", "primary sound",
    "主声音捕获", "主声音驱动", "主声音",
]

# Host API 优先级（越靠前越优先）
HOST_PRIORITY = ("WASAPI", "MME", "DirectSound", "WDM-KS")

# —— 识别文本保存路径 ——
TRANSCRIPT_SAVE_PATH = r"D:\Agent\Datasets\VOICE\transcript.txt"

# —— 终端指令（大小写不敏感，也支持包含关键词的命令）——
START_COMMANDS = ("开始", "开始采集", "开始录音", "start", "go", "y", "yes", "好")
STOP_COMMANDS  = ("完毕", "采集完毕", "结束", "停止", "完成", "stop", "end", "quit", "q")

# —— TTS ——
# 句首占位音节：替正文"挡刀"，解决句首字发音不清
# 可选："嗯，" / "喂，" / "啊，" / ""（空前缀=不启用）
TTS_PREFIX = "嗯，"
SPEED = 1.0
SILENCE_SCALE = 1.0
PAD_SECONDS = 0.15

# —— 响度归一化 ——
TARGET_LOUDNESS_DB = -18.0
MAX_GAIN_DB = 20.0

# —— 播放 ——
PLAY_SR = 48000               # 播放用采样率（重采样后）
SAVE_TTS_AUDIO = True         # 是否将合成语音另存为 wav
TTS_OUTPUT_PATH = r"D:\Agent\Datasets\VOICE\tts_output.wav"
# ═══════════════════════════════════════════════════════


# ─────────────────────────────────────────────────────
# 设备检测与选择
# ─────────────────────────────────────────────────────
def list_input_devices():
    """扫描所有可用的采集（输入）设备"""
    devices = []
    for i, dev in enumerate(sd.query_devices()):
        if dev["max_input_channels"] > 0:
            hostapi = sd.query_hostapis(dev["hostapi"])["name"]
            devices.append({
                "index": i,
                "name": dev["name"],
                "hostapi": hostapi,
                "channels": dev["max_input_channels"],
                "default_samplerate": dev["default_samplerate"],
                "is_default": i == sd.default.device[0],
            })
    return devices


def list_output_devices():
    """扫描所有可用的播放（输出）设备"""
    devices = []
    for i, dev in enumerate(sd.query_devices()):
        if dev["max_output_channels"] > 0:
            hostapi = sd.query_hostapis(dev["hostapi"])["name"]
            devices.append({
                "index": i,
                "name": dev["name"],
                "hostapi": hostapi,
                "channels": dev["max_output_channels"],
                "default_samplerate": dev["default_samplerate"],
                "is_default": i == sd.default.device[1],
            })
    return devices


def is_virtual_device(name):
    """判断设备名是否属于虚拟/映射设备"""
    low = name.lower()
    return any(k in low for k in VIRTUAL_KEYWORDS)


def print_device_list(devices, kind, selected_index=None):
    """打印设备列表（标记默认 / 自动选择 / 虚拟设备）"""
    title = "可用的采集（输入）设备" if kind == "input" else "可用的播放（输出）设备"
    print(f"\n🎧 {title}：")
    print("-" * 78)
    for n, dev in enumerate(devices, 1):
        tags = []
        if dev["is_default"]:
            tags.append("默认")
        if dev["index"] == selected_index:
            tags.append("✅ 自动选择")
        if is_virtual_device(dev["name"]):
            tags.append("虚拟/映射")
        tag = f"  ← {' / '.join(tags)}" if tags else ""
        print(f"  [{n}] {dev['name']}{tag}")
        print(f"       Host: {dev['hostapi']} | 通道: {dev['channels']} | "
              f"默认采样率: {dev['default_samplerate']:.0f}")
    print("-" * 78)


def host_priority_rank(hostapi_name):
    for i, key in enumerate(HOST_PRIORITY):
        if key.lower() in hostapi_name.lower():
            return i
    return len(HOST_PRIORITY)


def device_score(dev, kind):
    """排序键（越小越优）：真实设备 > 默认设备 > Host 兼容性 > 名称偏好"""
    low = dev["name"].lower()
    # 输入设备额外偏好主麦克风，尽量避开前置面板 FrontMic
    if kind == "input":
        if "front" in low or "前置" in dev["name"]:
            name_rank = 2
        elif any(k in dev["name"] or k in low for k in ("麦克风", "microphone", "mic")):
            name_rank = 0
        else:
            name_rank = 1
    else:
        name_rank = 0
    return (
        1 if is_virtual_device(dev["name"]) else 0,
        0 if dev["is_default"] else 1,
        host_priority_rank(dev["hostapi"]),
        name_rank,
        dev["index"],
    )


def auto_select_device(devices, kind):
    """自动挑选最优的真实物理设备，返回 sounddevice 设备索引"""
    if not devices:
        raise RuntimeError(f"没有可用的{'采集' if kind == 'input' else '播放'}设备")

    ranked = sorted(devices, key=lambda d: device_score(d, kind))
    best = ranked[0]
    kind_label = "采集" if kind == "input" else "播放"

    if is_virtual_device(best["name"]):
        print(f"⚠ 未检测到真实物理{kind_label}设备，退而使用: "
              f"[{best['index']}] {best['name']} ({best['hostapi']})")
    else:
        reason = "系统默认真实硬件" if best["is_default"] else "真实硬件中的最优候选"
        print(f"✅ 自动选择{kind_label}设备: [{best['index']}] {best['name']}"
              f" ({best['hostapi']})  ← {reason}")
    return best["index"]


def resolve_device(configured_index, kind):
    """优先使用配置的设备索引；未配置则自动选择最优物理设备"""
    devices = list_input_devices() if kind == "input" else list_output_devices()
    if not devices:
        raise RuntimeError(f"没有可用的{'采集' if kind == 'input' else '播放'}设备")

    if configured_index is not None:
        match = next((d for d in devices if d["index"] == configured_index), None)
        if match is not None:
            print(f"✅ 使用配置的设备: [{match['index']}] {match['name']}")
            if is_virtual_device(match["name"]):
                print("⚠ 注意：该设备看起来是虚拟/映射设备，可能录不到真实声音或无声")
            print_device_list(devices, kind, selected_index=configured_index)
            return configured_index
        print(f"⚠ 配置的设备索引 {configured_index} 不可用，转为自动选择")

    selected = auto_select_device(devices, kind)
    print_device_list(devices, kind, selected_index=selected)
    return selected


# ─────────────────────────────────────────────────────
# 终端指令判断
# ─────────────────────────────────────────────────────
def is_start_command(text):
    t = text.strip().lower()
    return t in START_COMMANDS or any(k in t for k in ("开始", "start", "go"))


def is_stop_command(text):
    t = text.strip().lower()
    return t in STOP_COMMANDS or any(
        k in t for k in ("完毕", "结束", "停止", "完成", "stop", "end", "quit")
    )


def wait_for_start():
    """提示是否开始采集，等待用户输入开始指令"""
    print("\n▶ 是否开始采集声音？")
    print(f"   输入「开始」并回车即可开始（支持: {', '.join(START_COMMANDS)}）")
    while True:
        try:
            cmd = input(">>> ").strip()
        except (EOFError, KeyboardInterrupt):
            print("\n已取消")
            return False
        if is_start_command(cmd):
            return True
        print(f"⚠ 未识别指令「{cmd}」，请输入「开始」")


# ─────────────────────────────────────────────────────
# 音频采集
# ─────────────────────────────────────────────────────
def pick_input_config(device, target_sr):
    """为输入设备挑选可用配置：优先目标采样率，其次设备默认采样率"""
    dev_info = sd.query_devices(device)
    candidate_srs = [target_sr]
    default_sr = int(round(dev_info["default_samplerate"]))
    if default_sr != target_sr:
        candidate_srs.append(default_sr)

    for sr in candidate_srs:
        for ch in (1, 2):
            try:
                sd.check_input_settings(device=device, samplerate=sr,
                                        channels=ch, dtype="int16")
                return sr, ch
            except Exception:
                continue
    raise RuntimeError("无法找到设备支持的输入配置，请检查麦克风驱动")


def resample_audio(samples, src_sr, dst_sr):
    """重采样：优先 soxr，其次 scipy，均不可用时原样返回"""
    if src_sr == dst_sr:
        return np.asarray(samples, dtype=np.float32)
    try:
        import soxr
        return soxr.resample(samples, src_sr, dst_sr).astype(np.float32)
    except ImportError:
        pass
    try:
        import scipy.signal as sig
        from math import gcd
        g = gcd(dst_sr, src_sr)
        return sig.resample_poly(samples, dst_sr // g, src_sr // g).astype(np.float32)
    except ImportError:
        print("   ℹ 未安装 soxr/scipy，跳过重采样")
        return np.asarray(samples, dtype=np.float32)


def capture_audio_until_stop(device, target_sr=RECORD_TARGET_SR):
    """
    使用指定输入设备持续采集，直到用户在终端输入停止指令。
    返回 (float32 单声道 [-1,1] 音频, 采样率)
    """
    dev_info = sd.query_devices(device)
    actual_sr, channels = pick_input_config(device, target_sr)
    print(f"\n🎤 使用输入设备: [{device}] {dev_info['name']} ({dev_info['hostapi']})")
    print(f"   录制配置: {actual_sr} Hz / {channels} 声道")
    if actual_sr != target_sr:
        print(f"   ⚠ 设备不支持 {target_sr} Hz，录制后将重采样到 {target_sr} Hz")

    chunks = []
    peak_holder = [0]

    def callback(indata, frames, t, status):
        if status:
            print(f"\n[状态] {status}", file=sys.stderr)
        chunks.append(indata.copy())
        cur = int(np.max(np.abs(indata)))
        if cur > peak_holder[0]:
            peak_holder[0] = cur

    print("\n🔴 正在采集声音...")
    try:
        with sd.InputStream(device=device, samplerate=actual_sr,
                            channels=channels, dtype="int16",
                            callback=callback):
            start = time.time()
            while True:
                try:
                    cmd = input("🎙 采集中，输入「完毕」并回车结束采集: ").strip()
                except (EOFError, KeyboardInterrupt):
                    print("\n⏹ 检测到中断，结束采集")
                    break
                if is_stop_command(cmd):
                    print("⏹ 收到结束指令，停止采集")
                    break
                if cmd == "":
                    elapsed = time.time() - start
                    print(f"   已采集 {elapsed:.1f}s，输入「完毕」结束采集")
                else:
                    print(f"⚠ 未识别指令「{cmd}」，输入「完毕」结束采集")
    except Exception as e:
        raise RuntimeError(f"录音失败: {e}")

    if not chunks:
        raise RuntimeError("没有采集到任何音频数据")

    audio = np.concatenate(chunks, axis=0)
    if audio.ndim > 1:
        if audio.shape[1] > 1:
            audio = audio.mean(axis=1)
        else:
            audio = audio[:, 0]
    audio = audio.astype(np.float32) / 32768.0

    duration = len(audio) / actual_sr
    peak = float(np.max(np.abs(audio)))
    print(f"\n📊 采集结束: 时长 {duration:.2f}s | 峰值 {peak:.4f}")
    if peak < 0.001:
        print("⚠ 音频几乎完全静音，请检查麦克风是否被静音或选错设备")

    if actual_sr != target_sr:
        print(f"🔄 重采样: {actual_sr} Hz → {target_sr} Hz ...")
        audio = resample_audio(audio, actual_sr, target_sr)

    return audio, target_sr


# ─────────────────────────────────────────────────────
# ASR：语音转文本（Qwen3-ASR-0.6B int8）
# ─────────────────────────────────────────────────────
def load_asr_model():
    required = {
        "conv_frontend": os.path.join(ASR_MODEL_DIR, "conv_frontend.onnx"),
        "encoder":       os.path.join(ASR_MODEL_DIR, "encoder.int8.onnx"),
        "decoder":       os.path.join(ASR_MODEL_DIR, "decoder.int8.onnx"),
        "tokenizer":     os.path.join(ASR_MODEL_DIR, "tokenizer"),
    }
    for key, path in required.items():
        if not os.path.exists(path):
            raise FileNotFoundError(f"ASR 缺少 {key}: {path}")

    print("🔄 加载 ASR 模型（Qwen3-ASR-0.6B）...")
    recognizer = sherpa_onnx.OfflineRecognizer.from_qwen3_asr(
        conv_frontend=required["conv_frontend"],
        encoder=required["encoder"],
        decoder=required["decoder"],
        tokenizer=required["tokenizer"],
        num_threads=NUM_THREADS,
        sample_rate=ASR_SAMPLE_RATE,
        max_total_len=4096,
    )
    print("✅ ASR 加载完成")
    return recognizer


def transcribe(recognizer, audio, sample_rate=ASR_SAMPLE_RATE):
    """对音频做离线识别，返回识别文本"""
    stream = recognizer.create_stream()
    stream.accept_waveform(sample_rate, audio)
    recognizer.decode_stream(stream)
    return stream.result.text.strip()


# ─────────────────────────────────────────────────────
# 文本保存
# ─────────────────────────────────────────────────────
def save_transcript(text, path=TRANSCRIPT_SAVE_PATH):
    """将识别文本写入 txt 文件"""
    directory = os.path.dirname(path)
    if directory:
        os.makedirs(directory, exist_ok=True)
    content = text if text.endswith("\n") else text + "\n"
    with open(path, "w", encoding="utf-8") as f:
        f.write(content)
    print(f"✅ 文本已保存: {path}")


# ─────────────────────────────────────────────────────
# TTS：文本转语音（VITS MeloTTS zh_en）
# ─────────────────────────────────────────────────────
def load_tts_model():
    model_file   = os.path.join(TTS_MODEL_DIR, "model.onnx")
    tokens_file  = os.path.join(TTS_MODEL_DIR, "tokens.txt")
    lexicon_file = os.path.join(TTS_MODEL_DIR, "lexicon.txt")
    dict_dir     = os.path.join(TTS_MODEL_DIR, "dict")

    for path, name in [
        (model_file,   "model.onnx"),
        (tokens_file,  "tokens.txt"),
        (lexicon_file, "lexicon.txt"),
    ]:
        if not os.path.exists(path):
            raise FileNotFoundError(f"TTS 缺少 {name}: {path}")

    # dict_dir 在部分版本已废弃，做兼容
    vits_kwargs = dict(
        model=model_file,
        lexicon=lexicon_file,
        tokens=tokens_file,
        length_scale=1.4,      # 语速放慢，短词发音更充分
        noise_scale=0.6,       # 略降，声音更干净稳定
        noise_scale_w=0.7,     # 节奏变化收一点
    )

    if os.path.isdir(dict_dir):
        try:
            sherpa_onnx.OfflineTtsVitsModelConfig(dict_dir=dict_dir, **vits_kwargs)
            vits_kwargs["dict_dir"] = dict_dir
        except TypeError:
            print("   ℹ 当前版本不支持 dict_dir，已跳过")

    # 文本规范化 FST：日期 / 数字 / 电话
    rule_fsts = ",".join(
        os.path.join(TTS_MODEL_DIR, f)
        for f in ("date.fst", "number.fst", "phone.fst")
        if os.path.exists(os.path.join(TTS_MODEL_DIR, f))
    )

    print("\n🔄 加载 TTS 模型（vits-melo-tts-zh_en）...")
    tts_config = sherpa_onnx.OfflineTtsConfig(
        model=sherpa_onnx.OfflineTtsModelConfig(
            vits=sherpa_onnx.OfflineTtsVitsModelConfig(**vits_kwargs),
            num_threads=NUM_THREADS,
            debug=False,
            provider="cpu",
        ),
        rule_fsts=rule_fsts,
        max_num_sentences=2,   # 一次合成 2 句，减少句间被切碎
        silence_scale=1.0,     # 1.0 = 不压缩静音
    )
    if not tts_config.validate():
        raise ValueError("MeloTTS 配置校验失败")

    tts = sherpa_onnx.OfflineTts(tts_config)
    print(f"✅ TTS 加载完成（采样率 {tts.sample_rate} Hz）")
    return tts


def synthesize_speech(tts, text, speed=SPEED, silence_scale=SILENCE_SCALE):
    """调用 TTS 合成语音，兼容新旧版本 API"""
    if hasattr(sherpa_onnx, "OfflineTtsGenerationConfig") and hasattr(tts, "generate_with_config"):
        gen_cfg = sherpa_onnx.OfflineTtsGenerationConfig(
            sid=0,
            speed=speed,
            silence_scale=silence_scale,
        )
        return tts.generate_with_config(text, gen_cfg)
    print("   ℹ 当前版本无 GenerationConfig，回退到 generate()")
    return tts.generate(text, sid=0, speed=speed)


def normalize_loudness(samples, sr, target_db=None, max_gain_db=None):
    """分帧响度归一化：只提升弱段，不动已经很响的段，静音段不增益。"""
    if target_db is None:
        target_db = TARGET_LOUDNESS_DB
    if max_gain_db is None:
        max_gain_db = MAX_GAIN_DB

    x = np.asarray(samples, dtype=np.float32)
    hop, win = int(sr * 0.02), int(sr * 0.08)   # 20ms 步进，80ms 窗
    if len(x) < win:
        return x

    n = 1 + (len(x) - win) // hop
    rms = np.array([np.sqrt(np.mean(x[i*hop:i*hop+win]**2) + 1e-12) for i in range(n)])
    db = 20 * np.log10(rms + 1e-9)

    gain_db = np.clip(target_db - db, 0.0, max_gain_db)
    gain_db = np.where(db < -55, 0.0, gain_db)     # 静音段保持安静
    k = np.hanning(9); k /= k.sum()                # 平滑增益曲线，防爆音
    gain_db = np.convolve(np.pad(gain_db, 4, mode='edge'), k, mode='valid')

    centers = np.arange(n) * hop + win // 2
    gains = np.interp(np.arange(len(x)), centers, 10 ** (gain_db / 20))
    y = x * gains

    peak = float(np.max(np.abs(y)))
    if peak > 0.98:                                # 防削波
        y *= 0.98 / peak

    before = 20 * np.log10(np.sqrt(np.mean(x**2)) + 1e-9)
    after  = 20 * np.log10(np.sqrt(np.mean(y**2)) + 1e-9)
    print(f"   🔉 响度 {before:.1f} dB → {after:.1f} dB  |  峰值 {peak:.4f}")
    return y.astype(np.float32)


def pad_silence(samples, sr, seconds=PAD_SECONDS):
    """首尾垫静音"""
    n = int(sr * seconds)
    return np.concatenate([
        np.zeros(n, dtype=np.float32),
        np.asarray(samples, dtype=np.float32),
        np.zeros(n, dtype=np.float32),
    ])


def play_audio(samples, sample_rate, device):
    """重采样到 PLAY_SR 后在指定输出设备播放，失败时回退原采样率"""
    play_samples = resample_audio(samples, sample_rate, PLAY_SR)
    if len(play_samples) != len(samples):
        actual_sr = PLAY_SR
    else:
        actual_sr = sample_rate
    try:
        print(f"🔊 回放中（输出设备 {device}，{actual_sr} Hz）...")
        sd.play(play_samples, actual_sr, device=device, blocking=True)
        print("✅ 回放完成")
    except Exception as e:
        print(f"⚠ 回放失败（{actual_sr} Hz）: {e}")
        if actual_sr != sample_rate:
            try:
                sd.play(samples, sample_rate, device=device, blocking=True)
                print("✅ 回放完成（原采样率）")
            except Exception as e2:
                print(f"⚠ 回放失败（原采样率 {sample_rate} Hz）: {e2}")


def speak_text(tts, text, output_device):
    """对文本加句首占位前缀后合成、响度归一化、保存并播放"""
    full_text = TTS_PREFIX + text
    print(f"\n📝 待合成文本: {text}")
    print(f"📝 实际合成（含占位前缀）: {full_text}")

    t0 = time.time()
    audio = synthesize_speech(tts, full_text)
    elapsed = time.time() - t0

    if len(audio.samples) == 0:
        print("❌ TTS 生成失败（文本中可能有 lexicon 未收录的英文词）")
        return

    sr = audio.sample_rate

    # 顺序很重要：先归一化响度，再垫静音（避免静音段参与响度计算）
    samples = normalize_loudness(audio.samples, sr)
    samples = pad_silence(samples, sr, PAD_SECONDS)

    dur = len(samples) / sr
    rtf = elapsed / dur if dur > 0 else float("inf")

    if SAVE_TTS_AUDIO:
        directory = os.path.dirname(TTS_OUTPUT_PATH)
        if directory:
            os.makedirs(directory, exist_ok=True)
        sf.write(TTS_OUTPUT_PATH, samples, sr, subtype="PCM_16")
        print(f"✅ 合成完成: {TTS_OUTPUT_PATH}")

    print(f"   {sr} Hz / {dur:.2f}s / 耗时 {elapsed:.2f}s / RTF {rtf:.3f}")

    play_audio(samples, sr, output_device)


# ─────────────────────────────────────────────────────
# 主流程
# ─────────────────────────────────────────────────────
def main():
    print("=" * 60)
    print("🎙 自动语音对话程序：录音 → ASR → 保存文本 → TTS 播放")
    print("=" * 60)

    # 1. 设备检测与选择
    input_device = resolve_device(INPUT_DEVICE, "input")
    output_device = resolve_device(OUTPUT_DEVICE, "output")

    # 2. 等待用户确认开始采集
    if not wait_for_start():
        return

    # 3. 采集音频，直到用户输入结束指令
    audio, audio_sr = capture_audio_until_stop(input_device, RECORD_TARGET_SR)

    # 4. 语音转文本（ASR）
    print("\n" + "=" * 60)
    print("【步骤 1】语音转文本 (ASR)")
    print("=" * 60)
    recognizer = load_asr_model()
    t0 = time.time()
    text = transcribe(recognizer, audio, audio_sr)
    elapsed = time.time() - t0
    print(f"\n📝 识别结果:\n   {text}")
    print(f"   ⏱ {elapsed:.2f}s / 音频 {len(audio) / audio_sr:.2f}s")

    if not text:
        print("⚠ 未识别到有效文本，跳过保存与 TTS")
        return

    # 5. 保存识别文本到 txt
    save_transcript(text, TRANSCRIPT_SAVE_PATH)

    # 6. 文本转语音（TTS）并播放
    print("\n" + "=" * 60)
    print("【步骤 2】文本转语音 (TTS)")
    print("=" * 60)
    tts = load_tts_model()
    speak_text(tts, text, output_device)

    print("\n🎉 全部完成")


if __name__ == "__main__":
    main()
