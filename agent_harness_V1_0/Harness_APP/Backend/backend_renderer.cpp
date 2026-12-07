#include "backend_renderer.h"

#include "backend_event_handler.h"
#include "main_window.h"
#include "ui_theme.h"

#include <QColor>
#include <QFont>
#include <QJsonObject>
#include <QLabel>
#include <QListWidget>
#include <QListWidgetItem>
#include <QPointer>
#include <QStringList>
#include <QTextCharFormat>
#include <QTextCursor>
#include <QTextEdit>
#include <QTimer>


// ============================================================
// backend_renderer.cpp
//
// 四部分：
//   1. 基础文本 / Markdown / token 用量
//   2. 历史会话列表
//   3. 聊天区消息与流式回答
//   4. 工具调用块
//
// 注意：聊天区文字颜色全部来自当前主题（ui_theme.h）。
// 切换主题后由 rerenderChatForTheme 用 displayMessages 重绘，
// 不涉及任何网络/协议逻辑。
// ============================================================

namespace {

const ThemeColors &uiTheme()
{
    return themeColors(currentTheme());
}

} // namespace


// ============================================================
//  一、基础文本与 Markdown
// ============================================================

void insertChatText(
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


QString usageLineText(const QJsonObject &usage)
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


void insertUsageLine(
    QTextCursor &cursor,
    const QJsonObject &usage
)
{
    const QString text = usageLineText(usage);

    if (text.isEmpty()) {
        return;
    }

    QTextCharFormat format;

    format.setForeground(QColor(uiTheme().textMuted));
    format.setFontPointSize(9);

    cursor.insertText(text, format);
}


void appendUsageLine(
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


// 渲染一行文本中的行内格式。
// 递归处理，因此“粗体里套斜体”这类写法也能生效。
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
                format.setForeground(QColor(uiTheme().warning));
                format.setBackground(QColor(uiTheme().codeBg));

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


void insertMarkdown(
    QTextCursor &cursor,
    const QString &text
)
{
    QTextCharFormat base;

    base.setForeground(QColor(uiTheme().textSoft));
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
            codeFormat.setForeground(QColor(uiTheme().codeText));
            codeFormat.setBackground(QColor(uiTheme().codeBg));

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
            heading.setForeground(QColor(uiTheme().text));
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
            rule.setForeground(QColor(uiTheme().border));

            cursor.insertText(QString(40, QChar(0x2500)), rule);
            cursor.insertText(QStringLiteral("\n"), base);
            continue;
        }

        // 引用 >
        if (trimmed.startsWith(QStringLiteral("> "))) {
            QTextCharFormat quote = base;
            quote.setForeground(QColor(uiTheme().textMuted));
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
//  二、历史会话列表
// ============================================================

QListWidgetItem *findConversationItem(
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


// 把后端返回的会话摘要写入列表项文本与 tooltip。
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


void populateConversationList(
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

    // 尽量把选中项恢复到当前会话；没有则清空选择。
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


void upsertConversationItem(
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

        // 最近更新的会话移到列表顶部。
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


void setCurrentConversationLabel(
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


// ============================================================
//  三、聊天区
// ============================================================

void resetAssistantRenderState(BackendState &state)
{
    if (state.renderTimer) {
        state.renderTimer->stop();
    }

    state.renderDirty = false;
    state.assistantActive = false;
    state.assistantBlockPos = -1;
    state.assistantText.clear();
}


void renderHistoryMessages(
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
                uiTheme().accent,
                QFont::Bold
            );

            insertChatText(
                ui.chatView,
                QStringLiteral("\n"),
                uiTheme().text,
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

    // UI-only：保存一份展示记录，供主题切换时本地重绘。
    // 该字段不参与协议、不写入历史文件。
    state.displayMessages = messages;
}


void rerenderChatForTheme(
    const BackendUiRefs &ui,
    BackendState &state
)
{
    if (!ui.chatView) {
        return;
    }

    // 使用当前 displayMessages 重新走一次历史消息渲染。
    // 不发送任何请求，只更新本地 QTextDocument。
    const QJsonArray messages = state.displayMessages;

    renderHistoryMessages(ui, state, messages);
}


void renderAssistant(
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

    label.setForeground(QColor(uiTheme().accent));
    label.setFontWeight(QFont::Bold);

    cursor.insertText(QStringLiteral("助手"), label);
    cursor.insertText(QStringLiteral("\n"));

    // 正文（Markdown）
    insertMarkdown(cursor, state.assistantText);

    chatView->setTextCursor(cursor);
    chatView->ensureCursorVisible();

    chatView->setUpdatesEnabled(true);
}


void finalizeAssistant(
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
        uiTheme().textSoft,
        QFont::Normal
    );
}


void flushAssistantRender(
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


void scheduleAssistantRender(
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


void beginAssistant(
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
        uiTheme().accentHover,
        QFont::Bold
    );

    insertChatText(
        ui.chatView,
        QStringLiteral("\n"),
        uiTheme().text,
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


void appendChatError(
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
        uiTheme().error,
        QFont::Normal
    );
}


// ============================================================
//  四、工具调用块
// ============================================================

void resetToolRenderState(BackendState &state)
{
    if (state.toolRenderTimer) {
        state.toolRenderTimer->stop();
    }

    state.toolRenderDirty = false;
    state.toolRenderCallId.clear();
    state.activeToolCallId.clear();
    state.toolBlocks.clear();
}


// 从 blockPos 到文档末尾整块重绘当前活动工具块。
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
    dim.setForeground(QColor(uiTheme().textMuted));

    QTextCharFormat label;
    label.setForeground(QColor(uiTheme().warning));
    label.setFontWeight(QFont::Bold);

    QTextCharFormat cmdFmt;
    cmdFmt.setFontFamilies({QStringLiteral("Consolas")});
    cmdFmt.setForeground(QColor(uiTheme().text));
    cmdFmt.setBackground(QColor(uiTheme().codeBg));

    QTextCharFormat outFmt;
    outFmt.setFontFamilies({QStringLiteral("Consolas")});
    outFmt.setForeground(QColor(uiTheme().codeText));

    QTextCharFormat okFmt;
    okFmt.setForeground(QColor(uiTheme().accentHover));
    okFmt.setFontWeight(QFont::Bold);

    QTextCharFormat badFmt;
    badFmt.setForeground(QColor(uiTheme().error));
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

    // 界面只显示尾部，避免超长输出拖慢 QTextEdit。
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

    // 工具调用开始前，先结束正在流式输出的助手回答块。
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

    // 内存里也只保留尾部，防止长时间运行命令累积过多文本。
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
