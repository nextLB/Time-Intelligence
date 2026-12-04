
#include "backend_event_handler.h"

#include "main_window.h"

#include <QColor>
#include <QDialog>
#include <QFont>
#include <QFontMetrics>
#include <QJsonArray>
#include <QJsonDocument>
#include <QJsonObject>
#include <QJsonParseError>
#include <QLabel>
#include <QLineEdit>
#include <QListWidget>
#include <QListWidgetItem>
#include <QPointer>
#include <QPushButton>
#include <QStackedWidget>
#include <QStringList>
#include <QTextCharFormat>
#include <QTextCursor>
#include <QTextEdit>
#include <QTimer>

#include <cstdio>


// ============================================================
// 基础文本插入
// ============================================================

static void insertChatText(
    QTextEdit *chatView,
    const QString &text,
    const QString &color,
    int fontWeight
)
{
    if (!chatView) {
        return;
    }

    QTextCursor cursor(chatView->document());

    cursor.movePosition(QTextCursor::End);

    QTextCharFormat format;

    format.setForeground(QColor(color));
    format.setFontWeight(fontWeight);

    cursor.insertText(text, format);

    chatView->setTextCursor(cursor);
    chatView->ensureCursorVisible();
}


static QString usageLineText(const QJsonObject &usage)
{
    const int promptTokens =
        usage.value("prompt_tokens").toInt(0);
    const int completionTokens =
        usage.value("completion_tokens").toInt(0);
    const int totalTokens =
        usage.value("total_tokens").toInt(0);

    if (promptTokens <= 0 &&
        completionTokens <= 0 &&
        totalTokens <= 0) {
        return QString();
    }

    return QStringLiteral("输入 %1 · 输出 %2 · 合计 %3 tokens")
        .arg(promptTokens)
        .arg(completionTokens)
        .arg(totalTokens);
}


static void insertUsageLine(
    QTextCursor &cursor,
    const QJsonObject &usage
)
{
    const QString text = usageLineText(usage);

    if (text.isEmpty()) {
        return;
    }

    QTextCharFormat format;

    format.setForeground(QColor("#7C8B9A"));
    format.setFontPointSize(9);

    cursor.insertText(text, format);
}


static void appendUsageLine(
    QTextEdit *chatView,
    const QJsonObject &usage
)
{
    if (!chatView) {
        return;
    }

    QTextCursor cursor(chatView->document());

    cursor.movePosition(QTextCursor::End);
    insertUsageLine(cursor, usage);

    chatView->setTextCursor(cursor);
    chatView->ensureCursorVisible();
}


// ============================================================
// 轻量 Markdown 渲染
//   支持：**粗体** / *斜体* / `行内代码` / ~~删除线~~
//   支持：# 标题 / - 列表 / > 引用 / ``` 代码块 / --- 分隔线
// ============================================================

static void insertInlineMarkdown(
    QTextCursor &cursor,
    const QString &text,
    const QTextCharFormat &base
)
{
    QString plain;
    const int n = text.size();
    int i = 0;

    auto flushPlain = [&]() {
        if (!plain.isEmpty()) {
            cursor.insertText(plain, base);
            plain.clear();
        }
    };

    while (i < n) {
        const QChar ch = text.at(i);

        // **粗体** / __粗体__
        if (i + 1 < n &&
            ((ch == QChar('*') && text.at(i + 1) == QChar('*')) ||
             (ch == QChar('_') && text.at(i + 1) == QChar('_')))) {

            const QString marker = text.mid(i, 2);
            const int close = text.indexOf(marker, i + 2);

            if (close != -1) {
                flushPlain();

                QTextCharFormat format = base;
                format.setFontWeight(
                    base.fontWeight() >= QFont::Bold
                        ? QFont::Normal
                        : QFont::Bold
                );

                insertInlineMarkdown(
                    cursor,
                    text.mid(i + 2, close - i - 2),
                    format
                );

                i = close + 2;
                continue;
            }
        }

        // ~~删除线~~
        if (i + 1 < n &&
            ch == QChar('~') && text.at(i + 1) == QChar('~')) {

            const int close = text.indexOf(QStringLiteral("~~"), i + 2);

            if (close != -1) {
                flushPlain();

                QTextCharFormat format = base;
                format.setFontStrikeOut(true);

                insertInlineMarkdown(
                    cursor,
                    text.mid(i + 2, close - i - 2),
                    format
                );

                i = close + 2;
                continue;
            }
        }

        // *斜体* / _斜体_
        if (ch == QChar('*') || ch == QChar('_')) {
            const bool isDouble =
                (i + 1 < n && text.at(i + 1) == ch);

            const int close = text.indexOf(ch, i + 1);

            const bool closeIsDouble =
                (close != -1 && close + 1 < n &&
                 text.at(close + 1) == ch);

            if (!isDouble && close != -1 && !closeIsDouble) {
                flushPlain();

                QTextCharFormat format = base;
                format.setFontItalic(true);

                insertInlineMarkdown(
                    cursor,
                    text.mid(i + 1, close - i - 1),
                    format
                );

                i = close + 1;
                continue;
            }
        }

        // `行内代码`
        if (ch == QChar('`')) {
            const int close = text.indexOf(QChar('`'), i + 1);

            if (close != -1) {
                flushPlain();

                QTextCharFormat format = base;
                format.setFontFamilies({QStringLiteral("Consolas")});
                format.setForeground(QColor("#F2C97D"));
                format.setBackground(QColor("#0B1016"));

                cursor.insertText(
                    text.mid(i + 1, close - i - 1),
                    format
                );

                i = close + 1;
                continue;
            }
        }

        plain.append(ch);
        ++i;
    }

    flushPlain();
}


static void insertMarkdown(
    QTextCursor &cursor,
    const QString &text
)
{
    QTextCharFormat base;

    base.setForeground(QColor("#DCE5EE"));
    base.setFontWeight(QFont::Normal);

    const QStringList lines = text.split(QChar('\n'));

    bool inCodeBlock = false;

    for (const QString &line : lines) {
        const QString trimmed = line.trimmed();

        // ``` 代码块开关
        if (trimmed.startsWith(QStringLiteral("```"))) {
            inCodeBlock = !inCodeBlock;
            continue;
        }

        if (inCodeBlock) {
            QTextCharFormat codeFormat;
            codeFormat.setFontFamilies({QStringLiteral("Consolas")});
            codeFormat.setForeground(QColor("#C9D1D9"));
            codeFormat.setBackground(QColor("#0B1016"));

            cursor.insertText(line, codeFormat);
            cursor.insertText(QStringLiteral("\n"), base);
            continue;
        }

        // 空行 = 段落间隔
        if (trimmed.isEmpty()) {
            cursor.insertText(QStringLiteral("\n"), base);
            continue;
        }

        // 标题 # ## ### ...
        int level = 0;
        while (level < trimmed.size() &&
               trimmed.at(level) == QChar('#')) {
            ++level;
        }

        if (level >= 1 && level <= 6 &&
            level < trimmed.size() &&
            trimmed.at(level) == QChar(' ')) {

            static const double headingSizes[] =
                {0.0, 20.0, 18.0, 16.0, 15.0, 14.0, 14.0};

            QTextCharFormat heading = base;
            heading.setForeground(QColor("#E6EDF3"));
            heading.setFontWeight(QFont::Bold);
            heading.setFontPointSize(headingSizes[level]);

            insertInlineMarkdown(
                cursor,
                trimmed.mid(level + 1),
                heading
            );

            cursor.insertText(QStringLiteral("\n"), base);
            continue;
        }

        // 分隔线
        if (trimmed == QStringLiteral("---") ||
            trimmed == QStringLiteral("***") ||
            trimmed == QStringLiteral("___")) {

            QTextCharFormat rule = base;
            rule.setForeground(QColor("#344454"));

            cursor.insertText(QString(40, QChar(0x2500)), rule);
            cursor.insertText(QStringLiteral("\n"), base);
            continue;
        }

        // 引用 >
        if (trimmed.startsWith(QStringLiteral("> "))) {
            QTextCharFormat quote = base;
            quote.setForeground(QColor("#9FB0C0"));
            quote.setFontItalic(true);

            cursor.insertText(
                QString(QChar(0x2502)) + QChar(' '),
                quote
            );

            insertInlineMarkdown(cursor, trimmed.mid(2), quote);
            cursor.insertText(QStringLiteral("\n"), base);
            continue;
        }

        // 无序列表 - * +
        if (trimmed.startsWith(QStringLiteral("- ")) ||
            trimmed.startsWith(QStringLiteral("* ")) ||
            trimmed.startsWith(QStringLiteral("+ "))) {

            cursor.insertText(
                QString(QChar(0x2022)) + QChar(' '),
                base
            );

            insertInlineMarkdown(cursor, trimmed.mid(2), base);
            cursor.insertText(QStringLiteral("\n"), base);
            continue;
        }

        // 普通段落 / 有序列表
        insertInlineMarkdown(cursor, trimmed, base);
        cursor.insertText(QStringLiteral("\n"), base);
    }
}


// ============================================================
// 历史会话列表与历史消息渲染
// ============================================================

static QListWidgetItem *findConversationItem(
    QListWidget *list,
    const QString &conversationId
)
{
    if (!list || conversationId.isEmpty()) {
        return nullptr;
    }

    for (int i = 0; i < list->count(); ++i) {
        QListWidgetItem *item = list->item(i);

        if (item->data(Qt::UserRole).toString() == conversationId) {
            return item;
        }
    }

    return nullptr;
}


static void updateConversationItem(
    QListWidgetItem *item,
    const QJsonObject &conversation
)
{
    if (!item) {
        return;
    }

    const QString title =
        conversation.value("title").toString("新对话");
    const QString updatedAt =
        conversation.value("updated_at").toString();
    const int messageCount =
        conversation.value("message_count").toInt(0);

    item->setText(title);

    QString tooltip = title;

    if (!updatedAt.isEmpty()) {
        tooltip += QString("\n更新：%1").arg(updatedAt);
    }

    tooltip += QString("\n消息：%1 条").arg(messageCount);
    item->setToolTip(tooltip);
}


static void populateConversationList(
    const BackendUiRefs &ui,
    const BackendState &state,
    const QJsonArray &conversations
)
{
    if (!ui.conversationList) {
        return;
    }

    ui.conversationList->clear();

    for (const QJsonValue &value : conversations) {
        if (!value.isObject()) {
            continue;
        }

        const QJsonObject conversation = value.toObject();
        const QString conversationId =
            conversation.value("conversation_id").toString();

        if (conversationId.isEmpty()) {
            continue;
        }

        auto *item = new QListWidgetItem(ui.conversationList);

        item->setData(Qt::UserRole, conversationId);
        updateConversationItem(item, conversation);
    }

    QListWidgetItem *current = findConversationItem(
        ui.conversationList,
        state.currentConversationId
    );

    if (current) {
        ui.conversationList->setCurrentItem(current);
        ui.conversationList->scrollToItem(current);
    } else {
        ui.conversationList->clearSelection();
        ui.conversationList->setCurrentItem(nullptr);
    }
}


static void upsertConversationItem(
    const BackendUiRefs &ui,
    const QJsonObject &conversation
)
{
    if (!ui.conversationList) {
        return;
    }

    const QString conversationId =
        conversation.value("conversation_id").toString();

    if (conversationId.isEmpty()) {
        return;
    }

    QListWidgetItem *item = findConversationItem(
        ui.conversationList,
        conversationId
    );

    if (item) {
        updateConversationItem(item, conversation);

        const int row = ui.conversationList->row(item);

        if (row > 0) {
            item = ui.conversationList->takeItem(row);
            ui.conversationList->insertItem(0, item);
        }
    } else {
        item = new QListWidgetItem();
        item->setData(Qt::UserRole, conversationId);
        updateConversationItem(item, conversation);
        ui.conversationList->insertItem(0, item);
    }

    ui.conversationList->setCurrentItem(item);
    ui.conversationList->scrollToItem(item);
}


static void setCurrentConversationLabel(
    const BackendUiRefs &ui,
    const BackendState &state
)
{
    if (!ui.currentConversationLabel) {
        return;
    }

    if (!state.connected) {
        ui.currentConversationLabel->setText("当前：未连接");
        ui.currentConversationLabel->setToolTip(QString());
        return;
    }

    const QString title = state.currentConversationTitle.isEmpty()
        ? QStringLiteral("新对话")
        : state.currentConversationTitle;

    const QString fullText = QStringLiteral("当前：") + title;
    const QString elided = ui.currentConversationLabel->fontMetrics()
        .elidedText(fullText, Qt::ElideRight, 190);

    ui.currentConversationLabel->setText(elided);
    ui.currentConversationLabel->setToolTip(fullText);
}


static void resetAssistantRenderState(BackendState &state)
{
    if (state.renderTimer) {
        state.renderTimer->stop();
    }

    state.renderDirty = false;
    state.assistantActive = false;
    state.assistantBlockPos = -1;
    state.assistantText.clear();
}


static void resetToolRenderState(BackendState &state)
{
    if (state.toolRenderTimer) {
        state.toolRenderTimer->stop();
    }

    state.toolRenderDirty = false;
    state.toolRenderCallId.clear();
    state.activeToolCallId.clear();
    state.toolBlocks.clear();
}


static void renderHistoryMessages(
    const BackendUiRefs &ui,
    BackendState &state,
    const QJsonArray &messages
)
{
    if (!ui.chatView) {
        return;
    }

    resetAssistantRenderState(state);
    ui.chatView->clear();

    for (const QJsonValue &value : messages) {
        if (!value.isObject()) {
            continue;
        }

        const QJsonObject message = value.toObject();
        const QString role = message.value("role").toString();
        const QString content = message.value("content").toString();

        if (role == "user") {
            appendChatUserMessage(ui, state, content);
        } else if (role == "assistant") {
            insertChatText(
                ui.chatView,
                QStringLiteral("助手"),
                "#54CDB7",
                QFont::Bold
            );

            insertChatText(
                ui.chatView,
                QStringLiteral("\n"),
                "#E6EDF3",
                QFont::Normal
            );

            QTextCursor cursor(ui.chatView->document());

            cursor.movePosition(QTextCursor::End);
            insertMarkdown(cursor, content);

            const QJsonObject usage =
                message.value("usage").toObject();

            if (!usageLineText(usage).isEmpty()) {
                cursor.insertText(
                    QStringLiteral("\n"),
                    QTextCharFormat()
                );
                insertUsageLine(cursor, usage);
            }

            cursor.insertText(QStringLiteral("\n\n"), QTextCharFormat());

            ui.chatView->setTextCursor(cursor);
        }
    }

    ui.chatView->moveCursor(QTextCursor::End);
    ui.chatView->ensureCursorVisible();
}


// ============================================================
// 助手消息：流式增量重绘
// ============================================================

static void renderAssistant(
    QTextEdit *chatView,
    BackendState &state
)
{
    if (!chatView || state.assistantBlockPos < 0) {
        return;
    }

    chatView->setUpdatesEnabled(false);

    QTextCursor cursor(chatView->document());

    // 清空当前位置到文档末尾（即上一条助手消息的全部内容）
    cursor.setPosition(state.assistantBlockPos);
    cursor.movePosition(QTextCursor::End, QTextCursor::KeepAnchor);
    cursor.removeSelectedText();

    // 角色标签
    QTextCharFormat label;

    label.setForeground(QColor("#54CDB7"));
    label.setFontWeight(QFont::Bold);

    cursor.insertText(QStringLiteral("助手"), label);
    cursor.insertText(QStringLiteral("\n"));

    // 正文（Markdown）
    insertMarkdown(cursor, state.assistantText);

    chatView->setTextCursor(cursor);
    chatView->ensureCursorVisible();

    chatView->setUpdatesEnabled(true);
}


static void finalizeAssistant(
    QTextEdit *chatView,
    BackendState &state
)
{
    if (!state.assistantActive) {
        return;
    }

    if (state.renderTimer) {
        state.renderTimer->stop();
    }
    state.renderDirty = false;

    state.assistantActive = false;
    state.assistantBlockPos = -1;
    state.assistantText.clear();

    insertChatText(
        chatView,
        QStringLiteral("\n"),
        "#DCE5EE",
        QFont::Normal
    );
}


static void flushAssistantRender(
    QTextEdit *chatView,
    BackendState &state
)
{
    if (!state.renderDirty) {
        return;
    }

    state.renderDirty = false;
    renderAssistant(chatView, state);
}

static void scheduleAssistantRender(
    QTextEdit *chatView,
    BackendState &state
)
{
    if (!chatView || !state.assistantActive) {
        return;
    }

    state.renderDirty = true;

    if (!state.renderTimer) {
        state.renderTimer = new QTimer(chatView);
        state.renderTimer->setSingleShot(true);
        state.renderTimer->setInterval(40);

        QPointer<QTextEdit> safeChatView(chatView);
        QObject::connect(
            state.renderTimer,
            &QTimer::timeout,
            chatView,
            [safeChatView, &state]() {
                if (!safeChatView) {
                    return;
                }
                flushAssistantRender(safeChatView, state);
            }
        );
    }

    if (!state.renderTimer->isActive()) {
        state.renderTimer->start();
    }
}



static void renderToolBlock(
    QTextEdit *chatView,
    BackendState &state,
    const QString &callId
)
{
    if (!chatView || !state.toolBlocks.contains(callId)) {
        return;
    }

    ToolRenderState &ts = state.toolBlocks[callId];

    if (ts.blockPos < 0 || state.activeToolCallId != callId) {
        return;
    }

    chatView->setUpdatesEnabled(false);

    QTextCursor cursor(chatView->document());

    cursor.setPosition(ts.blockPos);
    cursor.movePosition(QTextCursor::End, QTextCursor::KeepAnchor);
    cursor.removeSelectedText();

    QTextCharFormat dim;
    dim.setForeground(QColor("#9FB0C0"));

    QTextCharFormat label;
    label.setForeground(QColor("#F2C97D"));
    label.setFontWeight(QFont::Bold);

    QTextCharFormat cmdFmt;
    cmdFmt.setFontFamilies({QStringLiteral("Consolas")});
    cmdFmt.setForeground(QColor("#E6EDF3"));
    cmdFmt.setBackground(QColor("#0B1016"));

    QTextCharFormat outFmt;
    outFmt.setFontFamilies({QStringLiteral("Consolas")});
    outFmt.setForeground(QColor("#C9D1D9"));

    QTextCharFormat okFmt;
    okFmt.setForeground(QColor("#69D8C4"));
    okFmt.setFontWeight(QFont::Bold);

    QTextCharFormat badFmt;
    badFmt.setForeground(QColor("#FF6B7A"));
    badFmt.setFontWeight(QFont::Bold);

    cursor.insertText(QStringLiteral("┌─ 工具调用 "), dim);
    cursor.insertText(ts.name, label);
    cursor.insertText(QStringLiteral("\n"), dim);

    if (!ts.command.isEmpty()) {
        cursor.insertText(QStringLiteral("│ $ "), dim);
        cursor.insertText(ts.command + QStringLiteral("\n"), cmdFmt);
    }

    cursor.insertText(QStringLiteral("│ 状态: "), dim);

    if (ts.status == "running") {
        cursor.insertText(QStringLiteral("执行中...\n"), label);
    } else if (ts.status == "success") {
        cursor.insertText(QStringLiteral("完成"), okFmt);
        cursor.insertText(
            QStringLiteral("  exit=%1  %2ms\n")
                .arg(ts.exitCode)
                .arg(ts.durationMs),
            dim
        );
    } else {
        QString statusText = QStringLiteral("失败");

        if (ts.status == "timed_out") {
            statusText = QStringLiteral("超时");
        } else if (ts.status == "denied") {
            statusText = QStringLiteral("已拒绝");
        }

        cursor.insertText(statusText, badFmt);
        cursor.insertText(
            QStringLiteral("  exit=%1  %2ms\n")
                .arg(ts.exitCode)
                .arg(ts.durationMs),
            dim
        );
    }

    QString output = ts.output;

    if (output.size() > 8000) {
        output = output.right(8000);
        output.prepend("...[仅显示尾部 8000 字符]\n");
    }

    if (!output.isEmpty()) {
        cursor.insertText(QStringLiteral("│ 输出:\n"), dim);

        const QStringList lines = output.split(QChar('\n'));

        for (const QString &line : lines) {
            cursor.insertText(QStringLiteral("│ "), dim);
            cursor.insertText(line + QStringLiteral("\n"), outFmt);
        }
    }

    cursor.insertText(
        QStringLiteral("└────────────────────────────────\n\n"),
        dim
    );

    chatView->setTextCursor(cursor);
    chatView->ensureCursorVisible();
    chatView->setUpdatesEnabled(true);
}


void beginToolCallBlock(
    const BackendUiRefs &ui,
    BackendState &state,
    const QString &callId,
    const QString &name,
    const QJsonObject &args
)
{
    if (!ui.chatView || callId.isEmpty()) {
        return;
    }

    finalizeAssistant(ui.chatView, state);

    QTextCursor endCursor(ui.chatView->document());

    endCursor.movePosition(QTextCursor::End);

    ToolRenderState ts;

    ts.blockPos = endCursor.position();
    ts.name = name;
    ts.command = args.value("command").toString();
    ts.status = "running";
    ts.output.clear();

    state.toolBlocks.insert(callId, ts);
    state.activeToolCallId = callId;
    state.toolRenderDirty = false;
    state.toolRenderCallId = callId;

    renderToolBlock(ui.chatView, state, callId);
}


void appendToolCallOutput(
    const BackendUiRefs &ui,
    BackendState &state,
    const QString &callId,
    const QString &chunk,
    bool isStderr
)
{
    Q_UNUSED(isStderr);

    if (!ui.chatView || !state.toolBlocks.contains(callId) || chunk.isEmpty()) {
        return;
    }

    ToolRenderState &ts = state.toolBlocks[callId];

    ts.output += chunk;

    if (ts.output.size() > 16000) {
        ts.output = ts.output.right(16000);
    }

    if (state.activeToolCallId != callId) {
        return;
    }

    state.toolRenderDirty = true;
    state.toolRenderCallId = callId;

    if (!state.toolRenderTimer) {
        state.toolRenderTimer = new QTimer(ui.chatView);
        state.toolRenderTimer->setSingleShot(true);
        state.toolRenderTimer->setInterval(60);

        QPointer<QTextEdit> safeChatView(ui.chatView);

        QObject::connect(
            state.toolRenderTimer,
            &QTimer::timeout,
            ui.chatView,
            [safeChatView, &state]() {
                if (!safeChatView || !state.toolRenderDirty) {
                    return;
                }

                state.toolRenderDirty = false;
                renderToolBlock(
                    safeChatView,
                    state,
                    state.toolRenderCallId
                );
            }
        );
    }

    if (!state.toolRenderTimer->isActive()) {
        state.toolRenderTimer->start();
    }
}


void finishToolCallBlock(
    const BackendUiRefs &ui,
    BackendState &state,
    const QString &callId,
    const QJsonObject &result
)
{
    if (!ui.chatView || !state.toolBlocks.contains(callId)) {
        return;
    }

    ToolRenderState &ts = state.toolBlocks[callId];

    ts.exitCode = result.value("exit_code").toInt(-1);
    ts.durationMs = static_cast<qint64>(
        result.value("duration_ms").toDouble(0)
    );

    const bool ok = result.value("ok").toBool(false);
    const bool timedOut = result.value("timed_out").toBool(false);

    if (ts.status != "denied") {
        if (timedOut) {
            ts.status = "timed_out";
        } else if (ok) {
            ts.status = "success";
        } else {
            ts.status = "failed";
        }
    }

    const QString finalOut = result.value("stdout").toString();
    const QString finalErr = result.value("stderr").toString();

    if (!finalOut.isEmpty() || !finalErr.isEmpty()) {
        QString merged = finalOut;

        if (!finalErr.isEmpty()) {
            if (!merged.isEmpty()) {
                merged += "\n";
            }

            merged += "[stderr]\n" + finalErr;
        }

        ts.output = merged;
    }

    if (state.activeToolCallId == callId) {
        if (state.toolRenderTimer) {
            state.toolRenderTimer->stop();
        }

        state.toolRenderDirty = false;
        renderToolBlock(ui.chatView, state, callId);
        state.activeToolCallId.clear();
    }

    ts.finished = true;
}
static void beginAssistant(
    QTextEdit *chatView,
    BackendState &state
)
{
    finalizeAssistant(chatView, state);

    if (!chatView) {
        return;
    }

    QTextCursor endCursor(chatView->document());
    endCursor.movePosition(QTextCursor::End);

    state.assistantActive = true;
    state.assistantBlockPos = endCursor.position();
    state.assistantText.clear();
    state.renderDirty = false;
}


static void appendChatError(
    QTextEdit *chatView,
    BackendState &state,
    const QString &message
)
{
    if (!chatView) {
        return;
    }

    finalizeAssistant(chatView, state);

    insertChatText(
        chatView,
        QStringLiteral("失败：") + message + QStringLiteral("\n\n"),
        "#FF6B7A",
        QFont::Normal
    );
}


// ============================================================
// 账号 / 页面状态
// ============================================================

static void setAccountLabel(
    const BackendUiRefs &ui,
    const BackendState &state
)
{
    if (!ui.userIdLabel) {
        return;
    }

    if (!state.loggedIn) {
        ui.userIdLabel->setText("未登录");
        return;
    }

    const QString name = state.accountUsername.isEmpty()
        ? state.accountEmail
        : state.accountUsername;

    if (state.connected && !state.model.isEmpty()) {
        ui.userIdLabel->setText(
            QString("%1 · %2").arg(name).arg(state.model)
        );
    } else {
        ui.userIdLabel->setText(
            QString("已登录：%1（未连接）").arg(name)
        );
    }
}


void showAuthPage(const BackendUiRefs &ui)
{
    if (ui.pages && ui.authPage) {
        ui.pages->setCurrentWidget(ui.authPage);
    }
}


void showChatPage(const BackendUiRefs &ui)
{
    if (ui.pages && ui.chatPage) {
        ui.pages->setCurrentWidget(ui.chatPage);
    }
}


void setAuthStatus(
    const BackendUiRefs &ui,
    const QString &text
)
{
    if (ui.authStatusLabel) {
        ui.authStatusLabel->setText(text);
    }
}


void setAuthControlsEnabled(
    const BackendUiRefs &ui,
    const BackendState &state
)
{
    const bool enabled = !state.loggedIn && !state.authBusy;

    if (ui.loginAccountInput) {
        ui.loginAccountInput->setEnabled(enabled);
    }

    if (ui.loginPasswordInput) {
        ui.loginPasswordInput->setEnabled(enabled);
    }

    if (ui.loginButton) {
        ui.loginButton->setEnabled(enabled);
    }

    if (ui.registerEmailInput) {
        ui.registerEmailInput->setEnabled(enabled);
    }

    if (ui.registerCodeInput) {
        ui.registerCodeInput->setEnabled(enabled);
    }

    if (ui.sendCodeButton) {
        ui.sendCodeButton->setEnabled(enabled);
    }

    if (ui.registerUsernameInput) {
        ui.registerUsernameInput->setEnabled(enabled);
    }

    if (ui.registerPasswordInput) {
        ui.registerPasswordInput->setEnabled(enabled);
    }

    if (ui.registerButton) {
        ui.registerButton->setEnabled(enabled);
    }
}


// ============================================================
// 对外接口
// ============================================================

void setBackendUiDisconnected(
    const BackendUiRefs &ui,
    BackendState &state
)
{
    resetAssistantRenderState(state);
    resetToolRenderState(state);

    state.connected = false;
    state.userId = 0;
    state.skKey.clear();
    state.model.clear();
    state.currentConversationId.clear();
    state.currentConversationTitle.clear();
    state.historyBusy = false;

    if (ui.connectButton) {
        ui.connectButton->setEnabled(state.loggedIn);
    }

    if (ui.disconnectButton) {
        ui.disconnectButton->setEnabled(false);
    }

    if (ui.sendButton) {
        ui.sendButton->setEnabled(false);
    }

    setAccountLabel(ui, state);

    if (ui.conversationList) {
        ui.conversationList->clear();
    }

    setCurrentConversationLabel(ui, state);
    setHistoryControlsEnabled(ui, state);
    setAccountControlsEnabled(ui, state);
}


void setBackendUiUnauthenticated(
    const BackendUiRefs &ui,
    BackendState &state
)
{
    setBackendUiDisconnected(ui, state);

    state.loggedIn = false;
    state.accountId = 0;
    state.accountEmail.clear();
    state.accountUsername.clear();
    state.authBusy = false;
    state.accountBusy = false;

    if (ui.connectButton) {
        ui.connectButton->setEnabled(false);
    }

    if (ui.loginPasswordInput) {
        ui.loginPasswordInput->clear();
    }

    if (ui.registerPasswordInput) {
        ui.registerPasswordInput->clear();
    }

    if (ui.registerCodeInput) {
        ui.registerCodeInput->clear();
    }

    if (ui.profileDialog) {
        ui.profileDialog->hide();
    }

    if (ui.profileOldPasswordInput) {
        ui.profileOldPasswordInput->clear();
    }

    if (ui.profileNewPasswordInput) {
        ui.profileNewPasswordInput->clear();
    }

    if (ui.profileStatusLabel) {
        ui.profileStatusLabel->clear();
    }

    setAccountLabel(ui, state);
    showAuthPage(ui);
    setAuthControlsEnabled(ui, state);
    setAccountControlsEnabled(ui, state);
}


void setHistoryControlsEnabled(
    const BackendUiRefs &ui,
    const BackendState &state
)
{
    const bool enabled =
        state.connected &&
        !state.assistantActive &&
        !state.historyBusy;

    if (ui.newConversationButton) {
        ui.newConversationButton->setEnabled(enabled);
    }

    if (ui.refreshHistoryButton) {
        ui.refreshHistoryButton->setEnabled(enabled);
    }

    if (ui.saveConversationButton) {
        ui.saveConversationButton->setEnabled(enabled);
    }

    if (ui.conversationList) {
        ui.conversationList->setEnabled(enabled);
    }
}


void setAccountControlsEnabled(
    const BackendUiRefs &ui,
    const BackendState &state
)
{
    const bool enabled =
        state.loggedIn &&
        !state.assistantActive &&
        !state.accountBusy;

    if (ui.profileButton) {
        ui.profileButton->setEnabled(enabled);
    }

    if (ui.logoutButton) {
        ui.logoutButton->setEnabled(enabled);
    }

    const bool actionsEnabled =
        state.loggedIn && !state.accountBusy;

    if (ui.profileSaveButton) {
        ui.profileSaveButton->setEnabled(actionsEnabled);
    }

    if (ui.profileChangePasswordButton) {
        ui.profileChangePasswordButton->setEnabled(actionsEnabled);
    }
}


void openProfileDialog(
    const BackendUiRefs &ui,
    const BackendState &state
)
{
    if (!ui.profileDialog) {
        return;
    }

    if (ui.profileAccountIdLabel) {
        ui.profileAccountIdLabel->setText(
            QString("账号 ID：%1").arg(state.accountId)
        );
    }

    if (ui.profileEmailLabel) {
        ui.profileEmailLabel->setText(
            "邮箱：" + state.accountEmail
        );
    }

    if (ui.profileUsernameInput) {
        ui.profileUsernameInput->setText(
            state.accountUsername
        );
    }

    if (ui.profileOldPasswordInput) {
        ui.profileOldPasswordInput->clear();
    }

    if (ui.profileNewPasswordInput) {
        ui.profileNewPasswordInput->clear();
    }

    if (ui.profileStatusLabel) {
        ui.profileStatusLabel->clear();
    }

    setAccountControlsEnabled(ui, state);

    ui.profileDialog->show();
    ui.profileDialog->raise();
    ui.profileDialog->activateWindow();
}


void appendChatNotice(
    const BackendUiRefs &ui,
    BackendState &state,
    const QString &text,
    const QString &color
)
{
    if (!ui.chatView) {
        return;
    }

    finalizeAssistant(ui.chatView, state);

    insertChatText(
        ui.chatView,
        text + QStringLiteral("\n\n"),
        color,
        QFont::Normal
    );
}


void appendChatUserMessage(
    const BackendUiRefs &ui,
    BackendState &state,
    const QString &text
)
{
    if (!ui.chatView || text.trimmed().isEmpty()) {
        return;
    }

    finalizeAssistant(ui.chatView, state);

    insertChatText(
        ui.chatView,
        QStringLiteral("你"),
        "#69D8C4",
        QFont::Bold
    );

    insertChatText(
        ui.chatView,
        QStringLiteral("\n"),
        "#E6EDF3",
        QFont::Normal
    );

    // 用户输入同样走 Markdown 渲染
    QTextCursor cursor(ui.chatView->document());

    cursor.movePosition(QTextCursor::End);
    insertMarkdown(cursor, text);
    cursor.insertText(QStringLiteral("\n"), QTextCharFormat());

    ui.chatView->setTextCursor(cursor);
    ui.chatView->ensureCursorVisible();
}


// ============================================================
// 处理一条完整的后端 JSON 事件
// ============================================================

void handleBackendEvent(
    const QByteArray &line,
    const BackendUiRefs &ui,
    BackendState &state
)
{
    QJsonParseError parseError;

    const QJsonDocument document =
        QJsonDocument::fromJson(line, &parseError);

    if (parseError.error != QJsonParseError::NoError ||
        !document.isObject()) {

        fprintf(
            stderr,
            "[Harness] Invalid backend JSON event: %s\n",
            parseError.errorString().toUtf8().constData()
        );

        fflush(stderr);

        return;
    }

    const QJsonObject event = document.object();

    const QString eventType =
        event.value("type").toString();

    // --------------------------------------------------------
    // 0. 账号相关
    // --------------------------------------------------------

    if (eventType == "registered" ||
        eventType == "logged_in") {

        state.loggedIn = true;
        state.accountId = event.value("account_id").toInt(0);
        state.accountEmail = event.value("email").toString();
        state.accountUsername =
            event.value("username").toString();
        state.authBusy = false;
        state.accountBusy = false;

        if (ui.profileDialog) {
            ui.profileDialog->hide();
        }

        if (ui.loginPasswordInput) {
            ui.loginPasswordInput->clear();
        }

        if (ui.registerPasswordInput) {
            ui.registerPasswordInput->clear();
        }

        if (ui.registerCodeInput) {
            ui.registerCodeInput->clear();
        }

        if (ui.chatView) {
            ui.chatView->clear();
        }

        setBackendUiDisconnected(ui, state);
        showChatPage(ui);
        setAuthStatus(ui, QString());
        setAuthControlsEnabled(ui, state);
        setAccountControlsEnabled(ui, state);

        const QString name = state.accountUsername.isEmpty()
            ? state.accountEmail
            : state.accountUsername;

        appendChatNotice(
            ui,
            state,
            QString("登录成功：%1，请输入 sk-key 并点击连接")
                .arg(name),
            "#69D8C4"
        );

        if (ui.skKeyInput) {
            ui.skKeyInput->setFocus();
        }
    }

    else if (eventType == "code_sent") {
        state.authBusy = false;
        setAuthControlsEnabled(ui, state);

        const int expiresIn =
            event.value("expires_in").toInt(300);
        const int minutes = (expiresIn + 59) / 60;

        setAuthStatus(
            ui,
            QString("验证码已发送，%1 分钟内有效")
                .arg(minutes)
        );

        if (ui.registerCodeInput) {
            ui.registerCodeInput->setFocus();
        }
    }

    else if (eventType == "auth_error") {
        state.authBusy = false;
        setAuthControlsEnabled(ui, state);

        setAuthStatus(
            ui,
            "错误：" + event.value("message").toString()
        );
    }

    else if (eventType == "profile_updated") {
        state.accountBusy = false;
        state.accountUsername =
            event.value("username").toString();
        state.accountEmail = event.value("email").toString();

        if (ui.profileUsernameInput) {
            ui.profileUsernameInput->setText(
                state.accountUsername
            );
        }

        if (ui.loginAccountInput) {
            ui.loginAccountInput->setText(
                state.accountUsername
            );
        }

        if (ui.profileStatusLabel) {
            ui.profileStatusLabel->setText("用户名已更新");
        }

        setAccountLabel(ui, state);
        setAccountControlsEnabled(ui, state);
    }

    else if (eventType == "password_changed") {
        state.accountBusy = false;

        if (ui.profileOldPasswordInput) {
            ui.profileOldPasswordInput->clear();
        }

        if (ui.profileNewPasswordInput) {
            ui.profileNewPasswordInput->clear();
        }

        if (ui.profileStatusLabel) {
            ui.profileStatusLabel->setText("密码修改成功");
        }

        setAccountControlsEnabled(ui, state);
    }

    else if (eventType == "profile_error") {
        state.accountBusy = false;

        if (ui.profileStatusLabel) {
            ui.profileStatusLabel->setText(
                "错误：" + event.value("message").toString()
            );
        }

        setAccountControlsEnabled(ui, state);
    }

    else if (eventType == "logged_out") {
        state.accountBusy = false;

        if (ui.profileDialog) {
            ui.profileDialog->hide();
        }

        setBackendUiUnauthenticated(ui, state);
        setAuthStatus(ui, "已退出登录，可以切换账号");
    }

    // --------------------------------------------------------
    // 1. 连接建立
    // --------------------------------------------------------

    else if (eventType == "connected") {
        state.connected = true;
        state.userId = event.value("user_id").toInt(0);
        state.model = event.value("model").toString();
        state.historyBusy = false;
        state.authBusy = false;
        state.accountBusy = false;
        state.currentConversationId =
            event.value("conversation_id").toString();
        state.currentConversationTitle =
            event.value("title").toString("新对话");

        const int accountId =
            event.value("account_id").toInt(0);

        if (accountId > 0) {
            state.loggedIn = true;
            state.accountId = accountId;
            state.accountEmail = event.value("email").toString();
            state.accountUsername =
                event.value("username").toString();
        }

        if (ui.connectButton) {
            ui.connectButton->setEnabled(false);
        }

        if (ui.disconnectButton) {
            ui.disconnectButton->setEnabled(true);
        }

        if (ui.sendButton) {
            ui.sendButton->setEnabled(true);
        }

        setAccountLabel(ui, state);
        setCurrentConversationLabel(ui, state);
        setHistoryControlsEnabled(ui, state);
        setAuthControlsEnabled(ui, state);
        setAccountControlsEnabled(ui, state);
        showChatPage(ui);

        const QString name = state.accountUsername.isEmpty()
            ? state.accountEmail
            : state.accountUsername;

        appendChatNotice(
            ui,
            state,
            QString("已连接后端，账号=%1，模型=%2")
                .arg(name)
                .arg(state.model),
            "#69D8C4"
        );
    }

    // --------------------------------------------------------
    // 2. 连接失败
    // --------------------------------------------------------

    else if (eventType == "connect_failed") {
        const QString message =
            event.value("message").toString();

        state.authBusy = false;

        setBackendUiDisconnected(ui, state);
        setAuthControlsEnabled(ui, state);

        if (state.loggedIn) {
            appendChatNotice(
                ui,
                state,
                "连接失败：" + message,
                "#FF6B7A"
            );
        } else {
            setAuthStatus(ui, "连接失败：" + message);
            showAuthPage(ui);
        }
    }

    // --------------------------------------------------------
    // 3. 连接断开
    // --------------------------------------------------------

    else if (eventType == "disconnected") {
        setBackendUiDisconnected(ui, state);

        appendChatNotice(
            ui,
            state,
            "已断开模型连接，可重新输入 sk-key 连接",
            "#778595"
        );
    }

    // --------------------------------------------------------
    // 4. 模型开始生成回答
    // --------------------------------------------------------

    else if (eventType == "response_started") {
        if (ui.sendButton) {
            ui.sendButton->setEnabled(false);
        }

        beginAssistant(ui.chatView, state);
        setHistoryControlsEnabled(ui, state);
        setAccountControlsEnabled(ui, state);
    }

    // --------------------------------------------------------
    // 5. 接收模型流式文本片段
    // --------------------------------------------------------

    else if (eventType == "response_delta") {
        const int eventUserId =
            event.value("user_id").toInt(-1);

        if (eventUserId != state.userId) {
            return;
        }

        if (!state.assistantActive) {
            beginAssistant(ui.chatView, state);
        }

        state.assistantText += event.value("text").toString();

        scheduleAssistantRender(ui.chatView, state);
    }

    // --------------------------------------------------------
    // 6. 模型回答完成
    // --------------------------------------------------------

    else if (eventType == "response_done") {
        // 以完整文本为准做最后一次渲染
        state.assistantText = event.value("text").toString();

        if (state.renderTimer) {
            state.renderTimer->stop();
        }
        state.renderDirty = false;
        renderAssistant(ui.chatView, state);

        finalizeAssistant(ui.chatView, state);
        appendUsageLine(
            ui.chatView,
            event.value("usage").toObject()
        );
        setHistoryControlsEnabled(ui, state);
        setAccountControlsEnabled(ui, state);

        if (state.connected && ui.sendButton) {
            ui.sendButton->setEnabled(true);
        }
    }

    // --------------------------------------------------------
    // 6.5 多模态请求回执（联调阶段只确认收到）
    // --------------------------------------------------------

    else if (eventType == "multimodal_hybrid_received") {
        state.historyBusy = false;

        const int textLength =
            event.value("text_length").toInt(0);
        const int imageCount =
            event.value("image_count").toInt(0);
        const int totalBytes =
            event.value("total_bytes").toInt(0);

        appendChatNotice(
            ui,
            state,
            QString(
                "后端已收到多模态请求：文本 %1 字，"
                "图片 %2 张，共 %3 KB"
            )
                .arg(textLength)
                .arg(imageCount)
                .arg((totalBytes + 1023) / 1024),
            "#69D8C4"
        );

        if (state.connected && ui.sendButton) {
            ui.sendButton->setEnabled(true);
        }
    }

    // --------------------------------------------------------
    // 7. 后端或模型请求发生错误
    // --------------------------------------------------------

    else if (eventType == "error") {
        state.historyBusy = false;
        state.accountBusy = false;

        appendChatError(
            ui.chatView,
            state,
            event.value("message").toString()
        );

        setHistoryControlsEnabled(ui, state);
        setAccountControlsEnabled(ui, state);

        if (state.connected && ui.sendButton) {
            ui.sendButton->setEnabled(true);
        }
    }

    // --------------------------------------------------------
    // 8. 历史会话列表
    // --------------------------------------------------------

    else if (eventType == "history_list_result") {
        state.historyBusy = false;

        populateConversationList(
            ui,
            state,
            event.value("conversations").toArray()
        );

        setCurrentConversationLabel(ui, state);
        setHistoryControlsEnabled(ui, state);

        if (state.connected && !state.assistantActive && ui.sendButton) {
            ui.sendButton->setEnabled(true);
        }
    }

    // --------------------------------------------------------
    // 9. 历史会话载入 / 新建完成
    // --------------------------------------------------------

    else if (eventType == "history_loaded") {
        state.historyBusy = false;
        state.currentConversationId =
            event.value("conversation_id").toString();
        state.currentConversationTitle =
            event.value("title").toString("新对话");

        renderHistoryMessages(
            ui,
            state,
            event.value("messages").toArray()
        );

        if (ui.conversationList) {
            QListWidgetItem *item = findConversationItem(
                ui.conversationList,
                state.currentConversationId
            );

            if (item) {
                ui.conversationList->setCurrentItem(item);
                ui.conversationList->scrollToItem(item);
            } else {
                ui.conversationList->clearSelection();
                ui.conversationList->setCurrentItem(nullptr);
            }
        }

        setCurrentConversationLabel(ui, state);
        setHistoryControlsEnabled(ui, state);

        if (state.connected && ui.sendButton) {
            ui.sendButton->setEnabled(true);
        }
    }

    // --------------------------------------------------------
    // 10. 历史会话保存完成
    // --------------------------------------------------------

    else if (eventType == "history_saved") {
        const QJsonObject conversation =
            event.value("conversation").toObject();

        state.historyBusy = false;

        if (!conversation.isEmpty()) {
            upsertConversationItem(ui, conversation);

            const QString conversationId =
                conversation.value("conversation_id").toString();
            const QString title =
                conversation.value("title").toString();

            if (!conversationId.isEmpty()) {
                state.currentConversationId = conversationId;
            }

            if (!title.isEmpty()) {
                state.currentConversationTitle = title;
            }
        }

        setCurrentConversationLabel(ui, state);
        setHistoryControlsEnabled(ui, state);

        if (state.connected && !state.assistantActive && ui.sendButton) {
            ui.sendButton->setEnabled(true);
        }
    }

    // --------------------------------------------------------
    // 11. 历史会话操作失败
    // --------------------------------------------------------

    else if (eventType == "history_error") {
        state.historyBusy = false;

        appendChatNotice(
            ui,
            state,
            "历史会话：" + event.value("message").toString(),
            "#FF6B7A"
        );

        // 加载失败时把列表选中项恢复到当前会话
        if (ui.conversationList) {
            QListWidgetItem *current = findConversationItem(
                ui.conversationList,
                state.currentConversationId
            );

            if (current) {
                ui.conversationList->setCurrentItem(current);
                ui.conversationList->scrollToItem(current);
            } else {
                ui.conversationList->clearSelection();
                ui.conversationList->setCurrentItem(nullptr);
            }
        }

        setHistoryControlsEnabled(ui, state);

        if (state.connected && !state.assistantActive && ui.sendButton) {
            ui.sendButton->setEnabled(true);
        }
    }

    // --------------------------------------------------------
    // 12. 其他暂未处理的事件
    // --------------------------------------------------------

    else {
        fprintf(
            stdout,
            "[Harness] Unknown event: %s\n",
            eventType.toUtf8().constData()
        );

        fflush(stdout);
    }
}
