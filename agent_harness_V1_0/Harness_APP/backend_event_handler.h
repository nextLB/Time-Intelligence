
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

    // 本次断开是否由用户主动发起（用于忽略正常的对端关闭错误）
    bool expectDisconnect = false;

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
};


// 将界面重置为未连接状态（不追加聊天提示）
void setBackendUiDisconnected(
    const BackendUiRefs &ui,
    BackendState &state
);


// 根据连接 / 流式 / 历史加载状态更新历史会话控件
void setHistoryControlsEnabled(
    const BackendUiRefs &ui,
    const BackendState &state
);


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
