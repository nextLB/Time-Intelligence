import os
import time
import numpy as np
import sherpa_onnx
import soundfile as sf
import sounddevice as sd

# ═══════════════════════════════════════════════════════
# 配置区
# ═══════════════════════════════════════════════════════
# —— ASR ——
ASR_MODEL_DIR = r"D:\Agent\Datasets\VOICE\Models\sherpa-onnx-qwen3-asr-0.6B-int8-2026-03-25"
AUDIO_FILE    = r"D:\Agent\Datasets\VOICE\test.wav"

# —— TTS：VITS MeloTTS 中英混合 ——
TTS_MODEL_DIR = r"D:\Agent\Datasets\VOICE\Models\vits-melo-tts-zh_en"
TTS_OUTPUT    = r"D:\Agent\Datasets\VOICE\tts_output.wav"

# 正文：不要在这里加占位符
TEXT_TO_SPEAK = "你好，这是 MeloTTS 中英文混合语音合成测试。Hello, this is a local TTS test."

# 句首占位音节：替正文"挡刀"，解决句首字发音不清
# 可选："嗯，" / "喂，" / "啊，" / ""（空前缀=不启用）
TTS_PREFIX = "嗯，"

SPEED         = 1.0     # 语速：>1 变快，<1 变慢（用 length_scale 时保持 1.0）
SILENCE_SCALE = 1.0     # 1.0 = 不压缩句间静音
PAD_SECONDS   = 0.15    # 首尾垫静音秒数

# —— 响度归一化 ——
TARGET_LOUDNESS_DB = -18.0   # 目标响度，越小越响：-15 更响，-20 更保守
MAX_GAIN_DB        = 20.0    # 单帧最大提升量，防止放大底噪

NUM_THREADS   = 4
OUTPUT_DEVICE = 4        # 你的耳机 OHR730
PLAY_SR       = 48000    # 播放用采样率（重采样后）

ENABLE_ASR = True
ENABLE_TTS = True
# ═══════════════════════════════════════════════════════


# ─────────────────────────────────────────────────────
# ASR
# ─────────────────────────────────────────────────────
def load_asr():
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
        sample_rate=16000,
        max_total_len=4096,
    )
    print("✅ ASR 加载完成")
    return recognizer


def run_asr(recognizer):
    if not os.path.exists(AUDIO_FILE):
        print(f"❌ 音频不存在: {AUDIO_FILE}")
        return
    audio, sr = sf.read(AUDIO_FILE, dtype="float32", always_2d=False)
    if sr != 16000:
        print(f"⚠ 采样率 {sr}Hz，预期 16000Hz")
    if audio.ndim > 1:
        audio = audio.mean(axis=1)

    print(f"\n🎧 识别: {AUDIO_FILE}")
    t0 = time.time()
    stream = recognizer.create_stream()
    stream.accept_waveform(16000, audio)
    recognizer.decode_stream(stream)
    elapsed = time.time() - t0
    dur = len(audio) / 16000
    rtf = elapsed / dur if dur > 0 else float("inf")

    print(f"\n📝 ASR 结果:\n   {stream.result.text}")
    print(f"   ⏱ {elapsed:.2f}s / 音频 {dur:.2f}s / RTF {rtf:.3f}")


# ─────────────────────────────────────────────────────
# TTS (VITS MeloTTS zh_en)
# ─────────────────────────────────────────────────────
def load_tts():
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
        silence_scale=1.0,     # 当前版本在这里设，1.0 = 不压缩静音
    )
    if not tts_config.validate():
        raise ValueError("MeloTTS 配置校验失败")

    tts = sherpa_onnx.OfflineTts(tts_config)
    print(f"✅ TTS 加载完成（采样率 {tts.sample_rate} Hz）")
    return tts


def synthesize(tts, text):
    """优先用 GenerationConfig（可设 silence_scale），旧版本回退到 generate"""
    if hasattr(sherpa_onnx, "OfflineTtsGenerationConfig") and hasattr(tts, "generate_with_config"):
        gen_cfg = sherpa_onnx.OfflineTtsGenerationConfig(
            sid=0,
            speed=SPEED,
            silence_scale=SILENCE_SCALE,
        )
        return tts.generate_with_config(text, gen_cfg)
    print("   ℹ 当前版本无 GenerationConfig，回退到 generate()")
    return tts.generate(text, sid=0, speed=SPEED)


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


def pad_silence(samples, sr, seconds):
    n = int(sr * seconds)
    return np.concatenate([
        np.zeros(n, dtype=np.float32),
        np.asarray(samples, dtype=np.float32),
        np.zeros(n, dtype=np.float32),
    ])


def resample(samples, src_sr, dst_sr):
    if src_sr == dst_sr:
        return samples
    try:
        import scipy.signal as sig
        from math import gcd
        g = gcd(dst_sr, src_sr)
        return sig.resample_poly(samples, dst_sr // g, src_sr // g).astype(np.float32)
    except ImportError:
        print("   ℹ 未安装 scipy，跳过重采样（pip install scipy 可启用）")
        return samples


def run_tts(tts):
    full_text = TTS_PREFIX + TEXT_TO_SPEAK
    print(f"\n📝 原始文本:\n   {TEXT_TO_SPEAK}")
    print(f"📝 实际合成（含占位前缀）:\n   {full_text}")
    print(f"🔊 speed = {SPEED}  |  silence_scale = {SILENCE_SCALE}"
          f"  |  目标响度 = {TARGET_LOUDNESS_DB} dB")

    t0 = time.time()
    audio = synthesize(tts, full_text)
    elapsed = time.time() - t0

    if len(audio.samples) == 0:
        print("❌ 生成失败（文本中可能有 lexicon 未收录的英文词）")
        return

    sr = audio.sample_rate

    # 顺序很重要：先归一化响度，再垫静音（避免静音段参与响度计算）
    samples = normalize_loudness(audio.samples, sr)
    samples = pad_silence(samples, sr, PAD_SECONDS)

    dur = len(samples) / sr
    rtf = elapsed / dur if dur > 0 else float("inf")
    sf.write(TTS_OUTPUT, samples, sr, subtype="PCM_16")

    print(f"\n✅ 合成完成:")
    print(f"   {TTS_OUTPUT}")
    print(f"   {sr} Hz / {dur:.2f}s / 耗时 {elapsed:.2f}s / RTF {rtf:.3f}")

    print(f"\n🔊 回放（设备 {OUTPUT_DEVICE}）...")
    try:
        play_samples = resample(samples, sr, PLAY_SR)
        # 若 scipy 缺失导致没重采样，就按原采样率播，避免变调
        actual_sr = PLAY_SR if (sr == PLAY_SR or len(play_samples) != len(samples)) else sr
        sd.play(play_samples, actual_sr, device=OUTPUT_DEVICE, blocking=True)
        print("✅ 回放完成")
    except Exception as e:
        print(f"⚠ 回放失败: {e}")
        print(f"   手动试听: {TTS_OUTPUT}")


# ─────────────────────────────────────────────────────
# 主流程
# ─────────────────────────────────────────────────────
def main():
    if ENABLE_ASR:
        print("=" * 60)
        print("【任务 1】ASR")
        print("=" * 60)
        try:
            run_asr(load_asr())
        except Exception as e:
            print(f"❌ ASR 失败: {e}")

    if ENABLE_TTS:
        print("\n" + "=" * 60)
        print("【任务 2】TTS (vits-melo-tts-zh_en)")
        print("=" * 60)
        try:
            run_tts(load_tts())
        except Exception as e:
            print(f"❌ TTS 失败: {e}")

    print("\n🎉 全部完成")


if __name__ == "__main__":
    main()
