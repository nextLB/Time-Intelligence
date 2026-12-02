
#include "backend_event_handler.h"

#include "main_window.h"

#include <QColor>
#include <QFont>
#include <QJsonDocument>
#include <QJsonObject>
#include <QJsonParseError>
#include <QLabel>
#include <QPointer>
#include <QPushButton>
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
// 对外接口
// ============================================================

void setBackendUiDisconnected(
    const BackendUiRefs &ui,
    BackendState &state
)
{
    if (state.renderTimer) {
        state.renderTimer->stop();
    }
    state.renderDirty = false;

    state.connected = false;
    state.userId = 0;
    state.skKey.clear();
    state.model.clear();
    state.assistantActive = false;
    state.assistantBlockPos = -1;
    state.assistantText.clear();

    if (ui.connectButton) {
        ui.connectButton->setEnabled(true);
    }

    if (ui.disconnectButton) {
        ui.disconnectButton->setEnabled(false);
    }

    if (ui.sendButton) {
        ui.sendButton->setEnabled(false);
    }

    if (ui.userIdLabel) {
        ui.userIdLabel->setText("未连接");
    }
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
    // 1. 连接建立
    // --------------------------------------------------------

    if (eventType == "connected") {
        state.connected = true;
        state.userId = event.value("user_id").toInt(0);
        state.model = event.value("model").toString();

        if (ui.connectButton) {
            ui.connectButton->setEnabled(false);
        }

        if (ui.disconnectButton) {
            ui.disconnectButton->setEnabled(true);
        }

        if (ui.sendButton) {
            ui.sendButton->setEnabled(true);
        }

        if (ui.userIdLabel) {
            ui.userIdLabel->setText(
                QString("已连接 ID: %1 · %2")
                    .arg(state.userId)
                    .arg(state.model)
            );
        }

        appendChatNotice(
            ui,
            state,
            QString("已连接后端，ID=%1，模型=%2")
                .arg(state.userId)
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

        setBackendUiDisconnected(ui, state);

        appendChatNotice(
            ui,
            state,
            "连接失败：" + message,
            "#FF6B7A"
        );
    }

    // --------------------------------------------------------
    // 3. 连接断开
    // --------------------------------------------------------

    else if (eventType == "disconnected") {
        state.expectDisconnect = true;

        setBackendUiDisconnected(ui, state);

        appendChatNotice(
            ui,
            state,
            "已断开连接",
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

        if (state.connected && ui.sendButton) {
            ui.sendButton->setEnabled(true);
        }
    }

    // --------------------------------------------------------
    // 7. 后端或模型请求发生错误
    // --------------------------------------------------------

    else if (eventType == "error") {
        appendChatError(
            ui.chatView,
            state,
            event.value("message").toString()
        );

        if (state.connected && ui.sendButton) {
            ui.sendButton->setEnabled(true);
        }
    }

    // --------------------------------------------------------
    // 8. 其他暂未处理的事件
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
