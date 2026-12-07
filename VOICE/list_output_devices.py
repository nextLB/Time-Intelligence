import sounddevice as sd

print("可用的输出设备：")
print("-" * 70)
for i, dev in enumerate(sd.query_devices()):
    if dev["max_output_channels"] > 0:
        mark = "  ← 默认输出" if i == sd.default.device[1] else ""
        hostapi = sd.query_hostapis(dev["hostapi"])["name"]
        print(f"[{i}] {dev['name']}{mark}")
        print(f"     Host: {hostapi} | 输出通道: {dev['max_output_channels']}")
print("-" * 70)
print(f"当前默认输出设备索引: {sd.default.device[1]}")