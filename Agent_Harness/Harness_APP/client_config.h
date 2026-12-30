#ifndef CLIENT_CONFIG_H
#define CLIENT_CONFIG_H

// ============================================================
// client_config.h
//
// 客户端（Harness_APP）编译期全局配置。
//
// 修改后需要重新执行 CMake 构建才会生效，不提供运行时调整。
// 与 Agent/config.py 中对应的限制保持一致，修改其中一侧时
// 请同步检查另一侧。
// ============================================================

#include <QtGlobal>


namespace ClientConfig
{

// ---------------- 后端引擎地址 ----------------
// 部署/调试时修改这里即可切换连接目标。
inline constexpr const char *kBackendHost = "218.94.152.6";
inline constexpr quint16 kBackendPort = 20001;

// ---------------- 多模态图片限制 ----------------
// 与 Agent/config.py 的 MULTIMODAL_MAX_IMAGES /
// MULTIMODAL_MAX_IMAGE_BYTES / MULTIMODAL_MAX_TOTAL_BYTES 保持一致。
// 单条消息最多图片张数
inline constexpr int kMaxImages = 50;
// 单张图片压缩编码后的最大字节数（5MB）
inline constexpr qint64 kMaxImageBytes = 5LL * 1024 * 1024;
// 图片长边缩放上限（像素）；调大/调小会影响清晰度与单张体积
inline constexpr int kMaxImageEdge = 1568;
// 单条消息所有图片压缩编码后的总字节上限（100MB）
inline constexpr qint64 kMaxImageTotalBytes = 100LL * 1024 * 1024;

// ---------------- 文档附件限制 ----------------
// 单次可选择/批量上传的文档数量（PDF/TXT/CSV/DOCX/PPTX/XLSX/XLS）
inline constexpr int kMaxFiles = 10;

// ---------------- 文件上传超时（毫秒） ----------------
// 等待服务端确认 begin / 单个分片响应的超时
inline constexpr int kUploadResponseTimeoutMs = 30000;
// 发送 file_upload_end 后等待校验并保存结果的超时
inline constexpr int kUploadFinishTimeoutMs = 60000;

// ---------------- sk-key 校验 ----------------
// sk-key 最短长度（参考密钥为 sk- + 32 位）
inline constexpr int kMinSkKeyLength = 20;

// ---------------- 交互/渲染参数 ----------------
// 钉钉登录状态轮询间隔
inline constexpr int kDingTalkAuthPollIntervalMs = 1000;
// 流式助手回答的渲染节流间隔
inline constexpr int kAssistantRenderIntervalMs = 40;
// 工具调用输出的渲染节流间隔
inline constexpr int kToolRenderIntervalMs = 60;
// 聊天区自动滚动到底部的容差（像素）
inline constexpr int kBottomScrollTolerance = 48;
// 审批通知气泡尺寸/显示时长/边距
inline constexpr int kApprovalBubbleWidth = 380;
inline constexpr int kApprovalBubbleTimeoutMs = 10000;
inline constexpr int kApprovalBubbleMargin = 16;
inline constexpr int kApprovalBubbleGap = 10;

} // namespace ClientConfig


#endif // CLIENT_CONFIG_H
