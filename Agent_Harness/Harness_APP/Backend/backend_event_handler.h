#ifndef BACKEND_EVENT_HANDLER_H
#define BACKEND_EVENT_HANDLER_H

// ============================================================
// backend_event_handler.h
//
// 客户端“事件与状态层”。
//
// 包含三部分：
//   1. ToolRenderState / BackendState：客户端共享运行时状态；
//   2. 界面状态控制函数：页面切换、按钮启停、整体复位；
//   3. handleBackendEvent：后端事件总入口。
//
// 渲染细节（聊天区、历史栏、工具块、Markdown）在
// backend_renderer.h 中；本模块只决定“什么时候调用哪个渲染函数”。
// ============================================================

#include <QByteArray>
#include <QHash>
#include <QJsonArray>
#include <QString>

class QTextFrame;
class QTimer;
struct BackendUiRefs;


// ------------------------------------------------------------
// 单个客户端工具调用块的渲染状态
//
// 一次 tool_call_request 对应聊天区里的一个文本块。
// 这里记录该块的位置、状态和输出，供 backend_renderer 绘制。
// ------------------------------------------------------------
struct ToolRenderState
{
    QTextFrame *frame = nullptr;    // 工具卡片所在的文档 frame
    QString name;                   // 工具名
    QString command;                // 工具参数摘要
    bool engineSide = false;        // true=引擎执行，false=客户端执行
    QString status = "running";     // running/success/failed/timed_out/denied
    QString output;                 // 已累积输出
    int exitCode = 0;               // 进程退出码
    qint64 durationMs = 0;          // 执行耗时
    bool finished = false;          // 是否已收到最终结果
    bool recorded = false;          // 是否已写入 displayMessages（主题重绘用）
};


// ------------------------------------------------------------
// 客户端全局运行时状态
//
// Controller 持有实例，事件处理器和渲染模块通过引用读写。
// 这里只放数据，不放控件指针（控件在 BackendUiRefs 中）。
// ------------------------------------------------------------
struct BackendState
{
    // ---------------- 模型会话 ----------------
    bool connected = false;         // 是否已建立模型会话
    int userId = 0;                 // 后端分配的会话 ID
    QString skKey;                  // DeepSeek API Key（仅内存）
    QString model;                  // 当前模型名

    // ---------------- 助手流式输出 ----------------
    bool assistantActive = false;   // 是否正在接收助手回答
    QTextFrame *assistantFrame = nullptr; // 当前助手消息卡片
    QString assistantText;          // 已累积的助手文本
    QTimer *renderTimer = nullptr;  // 40ms 渲染节流定时器
    bool renderDirty = false;       // 是否有待刷新增量

    // ---------------- 历史会话 ----------------
    QString currentConversationId;      // 当前会话 ID
    QString currentConversationTitle;   // 当前会话标题
    bool historyBusy = false;           // 是否正在执行历史请求

    // ---------------- 文件上传 ----------------
    bool uploadBusy = false;            // 是否正在上传文件

    // ---------------- UI 展示记录 ----------------
    // 仅客户端使用：保存已渲染的 user/assistant 记录，
    // 主题切换时据此完整重绘聊天区。
    // 不参与任何请求/响应，也不影响服务端历史会话逻辑。
    QJsonArray displayMessages;

    // ---------------- 账号 ----------------
    bool loggedIn = false;          // 是否已登录
    int accountId = 0;              // 账号 ID
    QString accountEmail;           // 邮箱
    QString accountUsername;        // 用户名
    bool authBusy = false;          // 登录/注册/发码进行中
    bool resetBusy = false;         // 忘记密码发码/重置进行中
    bool accountBusy = false;       // 改资料/改密码/退出进行中

    // ---------------- 钉钉信箱 ----------------
    int mailboxUnreadCount = 0;     // 当前账号绑定钉钉身份的信箱未读数

    // ---------------- 工具调用渲染 ----------------
    QHash<QString, ToolRenderState> toolBlocks; // call_id -> 工具块
    QString activeToolCallId;                   // 当前正在渲染的 call_id
    QTimer *toolRenderTimer = nullptr;          // 60ms 渲染节流定时器
    bool toolRenderDirty = false;               // 是否有待刷新输出
    QString toolRenderCallId;                   // 待刷新的 call_id
};


// ============================================================
//  界面状态控制
// ============================================================

// 更新顶部“用户名 · 模型”或“未登录”标签。
void setAccountLabel(
    const BackendUiRefs &ui,
    const BackendState &state
);

// 显示登录/注册页。
void showAuthPage(const BackendUiRefs &ui);

// 显示聊天页。
void showChatPage(const BackendUiRefs &ui);

// 更新登录/注册页底部状态文案。
void setAuthStatus(
    const BackendUiRefs &ui,
    const QString &text
);

// 根据 loggedIn / authBusy 启停登录注册控件。
void setAuthControlsEnabled(
    const BackendUiRefs &ui,
    const BackendState &state
);

// 根据 resetBusy 启停重置密码弹窗内的控件。
void setResetControlsEnabled(
    const BackendUiRefs &ui,
    const BackendState &state
);

// 历史浏览依赖 loggedIn；新建/保存在模型连接后额外可用。
void setHistoryControlsEnabled(
    const BackendUiRefs &ui,
    const BackendState &state
);

// 根据 loggedIn / assistantActive / accountBusy 启停账号控件。
void setAccountControlsEnabled(
    const BackendUiRefs &ui,
    const BackendState &state
);

// 复位为“已登录但未连接模型”的界面状态。
// keepHistory=true 时保留历史列表与当前查看的对话；
// 退出登录或切换账号时必须使用 false。
void setBackendUiDisconnected(
    const BackendUiRefs &ui,
    BackendState &state,
    bool keepHistory = false
);

// 复位为“未登录”的界面状态（断线/退出登录时使用）。
void setBackendUiUnauthenticated(
    const BackendUiRefs &ui,
    BackendState &state
);

// 用当前账号信息填充并显示个人信息弹窗。
void openProfileDialog(
    const BackendUiRefs &ui,
    const BackendState &state
);


// ============================================================
//  后端事件总入口
// ============================================================

// 处理一条完整的后端 JSON 事件。
// line 为不含换行符的原始 JSON 字节串。
void handleBackendEvent(
    const QByteArray &line,
    const BackendUiRefs &ui,
    BackendState &state
);

#endif // BACKEND_EVENT_HANDLER_H
