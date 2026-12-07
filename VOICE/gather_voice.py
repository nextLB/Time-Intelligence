import sounddevice as sd
import soundfile as sf
import numpy as np
import soxr
import time
import os
import sys

# ═══════════════════════════════════════════════════════
# 配置区
# ═══════════════════════════════════════════════════════
OUTPUT_PATH   = r"D:\Agent\Datasets\VOICE\test.wav"
DURATION      = 10
TARGET_SR     = 16000
DEVICE        = 17   # 耳机 (OHR730) WASAPI，原生 16000Hz
OUTPUT_DEVICE = 4    # 耳机 (OHR730) 输出
GAIN_DB       = 0.0
# ═══════════════════════════════════════════════════════

# 常见虚拟音频设备关键词（命中则视为虚拟设备，录音时跳过）
VIRTUAL_KEYWORDS = ["virtual", "todesk", "vb-audio", "voicemeeter",
                    "cable", "loopback", "stereo mix", "混音"]


def is_virtual(name: str) -> bool:
    low = name.lower()
    return any(k in low for k in VIRTUAL_KEYWORDS)


def list_devices():
    print("\n🎧 可用的输入设备：")
    print("-" * 78)
    for i, dev in enumerate(sd.query_devices()):
        if dev["max_input_channels"] > 0:
            is_default = (i == sd.default.device[0])
            virtual = is_virtual(dev["name"])
            tags = []
            if is_default: tags.append("默认")
            if virtual:    tags.append("⚠虚拟设备")
            tag = f"  ← {' / '.join(tags)}" if tags else ""
            hostapi = sd.query_hostapis(dev["hostapi"])["name"]
            print(f"  [{i}] {dev['name']}{tag}")
            print(f"       Host: {hostapi} | 通道: {dev['max_input_channels']} | "
                  f"默认采样率: {dev['default_samplerate']:.0f}")
    print("-" * 78)


def auto_pick_device():
    """自动挑一个真实麦克风：优先默认设备，若默认是虚拟设备则找第一个非虚拟设备"""
    default_idx = sd.default.device[0]
    devices = sd.query_devices()

    if default_idx is not None and default_idx >= 0:
        name = devices[default_idx]["name"]
        if not is_virtual(name):
            return default_idx, name
        print(f"⚠ 默认设备是虚拟设备: [{default_idx}] {name}，将跳过")

    for i, dev in enumerate(devices):
        if dev["max_input_channels"] > 0 and not is_virtual(dev["name"]):
            return i, dev["name"]

    return None, None


def pick_audio_config(device, target_sr):
    dev_info = sd.query_devices(device)
    hostapi = sd.query_hostapis(dev_info["hostapi"])["name"]
    print(f"\n📋 使用设备: [{device}] {dev_info['name']}")
    print(f"   Host API: {hostapi}")
    print(f"   设备默认采样率: {dev_info['default_samplerate']:.0f} Hz")

    candidate_srs = [target_sr]
    default_sr = int(round(dev_info["default_samplerate"]))
    if default_sr != target_sr:
        candidate_srs.append(default_sr)

    for sr in candidate_srs:
        for ch in [1, 2]:
            try:
                sd.check_input_settings(device=device, samplerate=sr,
                                        channels=ch, dtype="int16")
                print(f"   ✅ 可用配置: {sr} Hz / {ch} 声道")
                if sr != target_sr:
                    print(f"   ⚠ 设备不支持 {target_sr} Hz，将用 {sr} Hz 录制后重采样")
                return sr, ch
            except Exception:
                continue

    raise RuntimeError("无法找到设备支持的输入配置，请检查麦克风驱动")


def record_and_save():
    # 1. 确定设备（手动指定优先，否则自动挑选）
    if DEVICE is not None:
        device = DEVICE
        if device < 0 or device >= len(sd.query_devices()):
            print(f"❌ DEVICE={device} 不是有效索引")
            list_devices(); return
        name = sd.query_devices(device)["name"]
        if is_virtual(name):
            print(f"⚠ 警告: 你手动指定的设备 [{device}] {name} 是虚拟设备，")
            print("   用它将录不到你真实说话的声音。建议改用 --list 找到真实麦克风。")
            input("   按 Enter 继续，或 Ctrl+C 退出...")
    else:
        device, name = auto_pick_device()
        if device is None:
            print("❌ 没有找到可用的真实麦克风设备")
            list_devices(); return
        print(f"\n🔍 自动选择的麦克风: [{device}] {name}")

    # 2. 配置
    try:
        actual_sr, actual_ch = pick_audio_config(device, TARGET_SR)
    except RuntimeError as e:
        print(f"❌ {e}")
        list_devices(); return

    # 3. 录音
    chunks = []
    peak_holder = [0]

    def callback(indata, frames, t, status):
        if status:
            print(f"\n[状态] {status}", file=sys.stderr)
        chunks.append(indata.copy())
        cur = int(np.max(np.abs(indata)))
        if cur > peak_holder[0]:
            peak_holder[0] = cur

    print(f"\n🎤 开始录音（{DURATION}s，Ctrl+C 提前结束）")
    print(f"   峰值实时显示，若一直为 0 说明麦克风没收到声音\n")

    try:
        with sd.InputStream(device=device, samplerate=actual_sr,
                            channels=actual_ch, dtype="int16",
                            callback=callback):
            start = time.time()
            try:
                while time.time() - start < DURATION:
                    elapsed = time.time() - start
                    level = min(30, peak_holder[0] // 1000)
                    bar = "█" * level + "░" * (30 - level)
                    print(f"\r   ⏱ {elapsed:5.1f}s  🔊 [{bar}]  peak={peak_holder[0]:5d}",
                          end="", flush=True)
                    time.sleep(0.05)
            except KeyboardInterrupt:
                print("\n\n⏹ 用户中断")
    except Exception as e:
        print(f"\n❌ 录音失败: {e}")
        return

    print()

    # 4. 合并处理
    if not chunks:
        print("❌ 没有采集到数据"); return
    audio = np.concatenate(chunks, axis=0)
    if audio.ndim > 1 and audio.shape[1] > 1:
        audio = audio.mean(axis=1)
    audio = audio.flatten().astype(np.float32)

    if actual_sr != TARGET_SR:
        print(f"🔄 重采样: {actual_sr} Hz → {TARGET_SR} Hz ...")
        audio = soxr.resample(audio, actual_sr, TARGET_SR)

    # 5. 静音检测
    peak = float(np.max(np.abs(audio)))
    rms  = float(np.sqrt(np.mean(audio ** 2)))
    print(f"\n📊 音频统计:")
    print(f"   峰值: {peak:.1f} / 32768  ({peak/32768*100:.1f}%)")
    print(f"   RMS : {rms:.1f}")

    if peak < 100:
        print("\n❌ 严重警告：音频几乎完全静音！")
        print("   1) 是否仍然选中了虚拟设备？用 --list 确认")
        print("   2) Windows 麦克风权限：设置→隐私→麦克风→允许桌面应用")
        print("   3) 麦克风在系统里是否被禁用或静音")
    elif peak < 2000:
        print("⚠ 音量偏低，建议调高系统麦克风增益，或把 GAIN_DB 设为 6~12")

    # 6. 增益
    if GAIN_DB != 0.0:
        audio = np.clip(audio * (10 ** (GAIN_DB / 20)), -32768, 32767)
        print(f"🔊 已应用增益 {GAIN_DB} dB")

    # 7. 保存 PCM_16
    audio_int16 = np.clip(audio, -32768, 32767).astype(np.int16)
    os.makedirs(os.path.dirname(OUTPUT_PATH) or ".", exist_ok=True)
    sf.write(OUTPUT_PATH, audio_int16, TARGET_SR, subtype="PCM_16")

    print(f"\n✅ 已保存:")
    print(f"   {OUTPUT_PATH}")
    print(f"   {os.path.getsize(OUTPUT_PATH)/1024:.1f} KB / "
          f"{len(audio_int16)/TARGET_SR:.2f}s / WAV PCM_16 {TARGET_SR}Hz 单声道")

    # 8. 回放验证（显式指定 OUTPUT_DEVICE）
    print(f"\n🔊 立即回放（能听到=采集成功）...")
    try:
        sd.play(audio_int16, TARGET_SR, device=OUTPUT_DEVICE)
        sd.wait()
        print("✅ 回放完成")
    except Exception as e:
        print(f"⚠ 回放失败: {e}")


if __name__ == "__main__":
    if len(sys.argv) > 1 and sys.argv[1] in ("--list", "-l"):
        list_devices()
    else:
        record_and_save()