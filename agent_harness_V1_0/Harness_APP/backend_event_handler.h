
#ifndef BACKEND_EVENT_HANDLER_H
#define BACKEND_EVENT_HANDLER_H

#include <QByteArray>
#include <QString>

class QTimer;
struct BackendUiRefs;


// 后端连接状态 + 聊天渲染状态
struct BackendState {
    bool connected = false;
    int userId = 0;
    QString skKey;
    QString model;

    // 当前助手流式消息的渲染状态（支持 Markdown 增量重绘）
    bool assistantActive = false;
    int assistantBlockPos = -1;
    QString assistantText;

    // 流式渲染节流：合并高频 delta，降低全量重绘开销
    QTimer *renderTimer = nullptr;
    bool renderDirty = false;

    // 历史会话状态
    QString currentConversationId;
    QString currentConversationTitle;
    bool historyBusy = false;

    // 账号登录状态
    bool loggedIn = false;
    int accountId = 0;
    QString accountEmail;
    QString accountUsername;
    bool authBusy = false;
    bool accountBusy = false;
};


// 将模型连接相关界面重置为未连接状态（保留账号登录态）
void setBackendUiDisconnected(
    const BackendUiRefs &ui,
    BackendState &state
);


// 断开服务器连接时重置账号与模型界面，并切回登录页
void setBackendUiUnauthenticated(
    const BackendUiRefs &ui,
    BackendState &state
);


// 根据连接 / 流式 / 历史加载状态更新历史会话控件
void setHistoryControlsEnabled(
    const BackendUiRefs &ui,
    const BackendState &state
);


// 根据登录 / 忙碌状态更新个人信息与切换账号按钮
void setAccountControlsEnabled(
    const BackendUiRefs &ui,
    const BackendState &state
);


// 打开并填充个人信息弹窗
void openProfileDialog(
    const BackendUiRefs &ui,
    const BackendState &state
);


// 更新登录 / 注册状态文本
void setAuthStatus(
    const BackendUiRefs &ui,
    const QString &text
);


// 根据登录 / 请求状态更新登录注册控件
void setAuthControlsEnabled(
    const BackendUiRefs &ui,
    const BackendState &state
);


// 切换登录页 / 聊天页
void showAuthPage(const BackendUiRefs &ui);
void showChatPage(const BackendUiRefs &ui);


// 在聊天区追加一条提示
void appendChatNotice(
    const BackendUiRefs &ui,
    BackendState &state,
    const QString &text,
    const QString &color
);


// 在聊天区追加用户消息
void appendChatUserMessage(
    const BackendUiRefs &ui,
    BackendState &state,
    const QString &text
);


// 处理一条完整的后端 JSON 事件
void handleBackendEvent(
    const QByteArray &line,
    const BackendUiRefs &ui,
    BackendState &state
);

#endif // BACKEND_EVENT_HANDLER_H
