#ifndef BACKEND_RENDERER_H
#define BACKEND_RENDERER_H

// ============================================================
// backend_renderer.h
//
// 客户端“渲染层”。
//
// 集中放所有把数据变成界面内容的函数：
//   1. 基础文本 / 轻量 Markdown / token 用量；
//   2. 历史会话列表；
//   3. 聊天区消息、流式助手回答、系统提示；
//   4. 工具调用块。
//
// 这些函数只操作控件，不发网络请求、不解释业务事件。
// ============================================================

#include <QJsonArray>
#include <QJsonObject>
#include <QString>

class QListWidget;
class QListWidgetItem;
class QTextCursor;
class QTextEdit;
struct BackendState;
struct BackendUiRefs;


// ============================================================
//  基础文本与 Markdown
// ============================================================

// 在聊天视图末尾插入一段纯文本（带颜色和字重）。
void insertChatText(
    QTextEdit *chatView,
    const QString &text,
    const QString &color,
    int fontWeight
);

// 生成 token 用量文本；没有有效数据时返回空字符串。
QString usageLineText(const QJsonObject &usage);

// 在指定光标位置插入 token 用量文本（灰色小字）。
void insertUsageLine(
    QTextCursor &cursor,
    const QJsonObject &usage
);

// 在聊天视图末尾追加 token 用量文本。
void appendUsageLine(
    QTextEdit *chatView,
    const QJsonObject &usage
);

// 按轻量 Markdown 规则渲染一段文本。
// 支持：**粗体** / *斜体* / `行内代码` / ~~删除线~~
//       # 标题 / - 列表 / > 引用 / ``` 代码块 / --- 分隔线
void insertMarkdown(
    QTextCursor &cursor,
    const QString &text
);


// ============================================================
//  历史会话列表
// ============================================================

// 在列表中查找指定会话 ID 的项；找不到返回 nullptr。
QListWidgetItem *findConversationItem(
    QListWidget *list,
    const QString &conversationId
);

// 用后端返回的 conversations 数组重建整个列表。
void populateConversationList(
    const BackendUiRefs &ui,
    const BackendState &state,
    const QJsonArray &conversations
);

// 更新一个会话项；不存在则插入到列表顶部。
void upsertConversationItem(
    const BackendUiRefs &ui,
    const QJsonObject &conversation
);

// 更新“当前：xxx”标签。
void setCurrentConversationLabel(
    const BackendUiRefs &ui,
    const BackendState &state
);


// ============================================================
//  聊天区
// ============================================================

// 停止并清理助手流式渲染状态（不删除已渲染文本）。
void resetAssistantRenderState(BackendState &state);

// 开始一条新的助手回答块。
void beginAssistant(
    QTextEdit *chatView,
    BackendState &state
);

// 按当前 assistantText 整块重绘助手回答。
// usage 非空时，同时把 token 用量画在助手卡片底部。
void renderAssistant(
    QTextEdit *chatView,
    BackendState &state,
    const QJsonObject &usage = QJsonObject()
);

// 结束助手回答块：停止定时器并清理流式状态（卡片保留在文档中）。
void finalizeAssistant(
    QTextEdit *chatView,
    BackendState &state
);

// 如果存在待刷新增量，立即重绘。
void flushAssistantRender(
    QTextEdit *chatView,
    BackendState &state
);

// 标记有增量并启动 40ms 节流定时器。
void scheduleAssistantRender(
    QTextEdit *chatView,
    BackendState &state
);

// 用历史记录列表重建聊天区。
void renderHistoryMessages(
    const BackendUiRefs &ui,
    BackendState &state,
    const QJsonArray &messages
);

// 主题切换后，用 BackendState::displayMessages 在本地重绘聊天区。
// 纯客户端 UI 操作，不发起任何网络请求。
void rerenderChatForTheme(
    const BackendUiRefs &ui,
    BackendState &state
);

// 在聊天区追加一条系统提示（指定颜色）。
void appendChatNotice(
    const BackendUiRefs &ui,
    BackendState &state,
    const QString &text,
    const QString &color
);

// 在聊天区追加一条用户消息（走 Markdown 渲染）。
void appendChatUserMessage(
    const BackendUiRefs &ui,
    BackendState &state,
    const QString &text
);

// 在聊天区追加一条错误信息（红色“失败：...”）。
void appendChatError(
    QTextEdit *chatView,
    BackendState &state,
    const QString &message
);


// ============================================================
//  工具调用块
// ============================================================

// 停止工具渲染定时器，并清空所有工具块状态。
void resetToolRenderState(BackendState &state);

// 开始一个工具调用块：记录起始位置并绘制初始状态。
void beginToolCallBlock(
    const BackendUiRefs &ui,
    BackendState &state,
    const QString &callId,
    const QString &name,
    const QJsonObject &args,
    bool engineSide = false
);

// 追加一段工具输出（stdout/stderr），按 60ms 节流重绘。
void appendToolCallOutput(
    const BackendUiRefs &ui,
    BackendState &state,
    const QString &callId,
    const QString &chunk,
    bool isStderr
);

// 收到最终结果：更新状态、输出和耗时，并做最后一次重绘。
void finishToolCallBlock(
    const BackendUiRefs &ui,
    BackendState &state,
    const QString &callId,
    const QJsonObject &result
);

#endif // BACKEND_RENDERER_H
