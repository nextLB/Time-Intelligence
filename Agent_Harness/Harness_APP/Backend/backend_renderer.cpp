#include "backend_renderer.h"

#include "backend_event_handler.h"
#include "client_config.h"
#include "main_window.h"
#include "ui_theme.h"

#include <QColor>
#include <QFont>
#include <QJsonObject>
#include <QLabel>
#include <QListWidget>
#include <QListWidgetItem>
#include <QPointer>
#include <QRegularExpression>
#include <QScrollBar>
#include <QStringList>
#include <QTextBlockFormat>
#include <QTextCharFormat>
#include <QTextCursor>
#include <QTextDocument>
#include <QTextEdit>
#include <QTextFrame>
#include <QTextFrameFormat>
#include <QTextTable>
#include <QTextTableFormat>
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

// 消息卡片 / 工具卡片底部有 padding + margin，判断“是否在底部”
// 时需要留出一定容差，否则会被误判成用户已经向上翻页。
constexpr int kBottomScrollTolerance =
    ClientConfig::kBottomScrollTolerance;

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


// ============================================================
//  消息卡片：方案 A 的 QTextEdit 矩形卡片
//
//  使用 InFlow 的 QTextFrame 承载一整条消息：
//    - frame 背景/边框/padding 负责“卡片”外观；
//    - 用户卡片用 leftMargin 推到右侧；
//    - 助手/工具卡片靠左；
//    - 流式更新时只清空当前 frame 内部再重绘。
// ============================================================

namespace {

int chatViewportWidth(QTextEdit *chatView)
{
    if (!chatView) {
        return 800;
    }

    const int width = chatView->viewport()->width();
    return width > 0 ? width : 800;
}


// 清空 frame 内部内容，但保留 frame 本身（背景、边框、padding 不丢）。
void clearFrameContents(QTextFrame *frame)
{
    if (!frame) {
        return;
    }

    QTextDocument *document = frame->document();

    if (!document) {
        return;
    }

    QTextCursor cursor(document);

    cursor.setPosition(frame->firstPosition());
    cursor.setPosition(frame->lastPosition(), QTextCursor::KeepAnchor);
    cursor.removeSelectedText();
}


// 在文档末尾插入一张消息卡片。
// user=true 用户卡片（靠右），tool=true 工具卡片，否则助手卡片（靠左）。
QTextFrame *insertCardFrame(
    QTextEdit *chatView,
    bool user,
    bool tool = false
)
{
    if (!chatView) {
        return nullptr;
    }

    QTextCursor cursor(chatView->document());

    cursor.movePosition(QTextCursor::End);

    const ThemeColors &colors = uiTheme();
    const int viewportWidth = chatViewportWidth(chatView);

    QTextFrameFormat format;

    format.setPosition(QTextFrameFormat::InFlow);
    format.setBorder(1);
    format.setBorderBrush(QBrush(QColor(colors.bubbleBorder)));
    format.setBackground(QBrush(QColor(
        user
            ? colors.userBubbleBg
            : (tool ? colors.toolCardBg : colors.assistantBubbleBg)
    )));
    format.setPadding(10);
    format.setMargin(0);
    format.setTopMargin(8);
    format.setBottomMargin(12);
    format.setLeftMargin(8);
    format.setRightMargin(0);

    if (user) {
        // 宽度 100% + 左侧缩进：视觉上得到靠右的卡片。
        format.setWidth(
            QTextLength(QTextLength::PercentageLength, 100)
        );
        format.setLeftMargin(
            qBound(48, int(viewportWidth * 0.30), 420)
        );
        format.setRightMargin(8);
    } else if (tool) {
        format.setWidth(
            QTextLength(QTextLength::PercentageLength, 92)
        );
    } else {
        format.setWidth(
            QTextLength(QTextLength::PercentageLength, 88)
        );
    }

    return cursor.insertFrame(format);
}


// 卡片顶部的“我”/“助手”角色标签。
void insertRoleLabel(QTextCursor &cursor, bool user)
{
    QTextBlockFormat blockFormat;

    blockFormat.setAlignment(
        user ? Qt::AlignRight : Qt::AlignLeft
    );
    blockFormat.setBottomMargin(4);

    cursor.setBlockFormat(blockFormat);

    QTextCharFormat roleFormat;

    roleFormat.setForeground(
        QColor(user ? uiTheme().accentHover : uiTheme().accent)
    );
    roleFormat.setFontWeight(QFont::Bold);
    roleFormat.setFontPointSize(9);

    cursor.insertText(
        user ? QStringLiteral("我") : QStringLiteral("助手"),
        roleFormat
    );
}


// 在助手卡片底部追加一段 token 用量。
void insertUsageBlock(
    QTextCursor &cursor,
    const QJsonObject &usage
)
{
    const QString text = usageLineText(usage);

    if (text.isEmpty()) {
        return;
    }

    cursor.insertBlock();

    QTextBlockFormat blockFormat = cursor.blockFormat();

    blockFormat.setAlignment(Qt::AlignLeft);
    blockFormat.setIndent(0);
    blockFormat.setTopMargin(6);
    blockFormat.setBottomMargin(0);

    cursor.setBlockFormat(blockFormat);

    QTextCharFormat format;

    format.setForeground(QColor(uiTheme().textMuted));
    format.setFontPointSize(9);

    cursor.insertText(text, format);
}

} // namespace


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


namespace {

// 把 Markdown 表格行拆成单元格。
QStringList splitTableRow(const QString &line)
{
    QString row = line.trimmed();

    if (row.startsWith(QChar('|'))) {
        row.remove(0, 1);
    }

    if (row.endsWith(QChar('|'))) {
        row.chop(1);
    }

    QStringList cells = row.split(QChar('|'));

    for (QString &cell : cells) {
        cell = cell.trimmed();
    }

    return cells;
}


bool isTableSeparatorCell(const QString &cell)
{
    QString value = cell.trimmed();

    if (value.isEmpty()) {
        return false;
    }

    if (value.startsWith(QChar(':'))) {
        value.remove(0, 1);
    }

    if (value.endsWith(QChar(':'))) {
        value.chop(1);
    }

    if (value.size() < 3) {
        return false;
    }

    for (const QChar ch : value) {
        if (ch != QChar('-')) {
            return false;
        }
    }

    return true;
}


bool isTableSeparatorRow(const QString &line)
{
    const QStringList cells = splitTableRow(line);

    if (cells.isEmpty()) {
        return false;
    }

    for (const QString &cell : cells) {
        if (!isTableSeparatorCell(cell)) {
            return false;
        }
    }

    return true;
}


// 根据分隔行里的冒号决定该列对齐方式。
Qt::Alignment tableColumnAlignment(
    const QString &separatorLine,
    int column
)
{
    const QStringList cells = splitTableRow(separatorLine);

    if (column < 0 || column >= cells.size()) {
        return Qt::AlignLeft;
    }

    const QString cell = cells.at(column).trimmed();
    const bool alignLeft = cell.startsWith(QChar(':'));
    const bool alignRight = cell.endsWith(QChar(':'));

    if (alignLeft && alignRight) {
        return Qt::AlignHCenter;
    }

    if (alignRight) {
        return Qt::AlignRight;
    }

    return Qt::AlignLeft;
}


// 在当前位置插入一张 GFM 表格，并把 cursor 移到表格之后。
void insertMarkdownTable(
    QTextCursor &cursor,
    const QStringList &header,
    const QString &separatorLine,
    const QList<QStringList> &rows,
    const QTextCharFormat &base
)
{
    const int columns = header.size();

    if (columns <= 0) {
        return;
    }

    QTextTableFormat tableFormat;

    tableFormat.setBorder(1);
    tableFormat.setBorderBrush(
        QBrush(QColor(uiTheme().tableBorder))
    );
    tableFormat.setCellSpacing(0);
    tableFormat.setCellPadding(5);
    tableFormat.setWidth(
        QTextLength(QTextLength::PercentageLength, 100)
    );
    tableFormat.setBackground(
        QBrush(QColor(uiTheme().assistantBubbleBg))
    );

    QTextTable *table = cursor.insertTable(
        rows.size() + 1,
        columns,
        tableFormat
    );

    if (!table) {
        return;
    }

    const auto fillCell = [&](
        int row,
        int column,
        const QString &text,
        bool headerCell
    ) {
        QTextTableCell cell = table->cellAt(row, column);

        QTextTableCellFormat cellFormat =
            cell.format().toTableCellFormat();

        cellFormat.setBackground(QBrush(QColor(
            headerCell
                ? uiTheme().tableHeaderBg
                : uiTheme().assistantBubbleBg
        )));
        cellFormat.setPadding(5);

        cell.setFormat(cellFormat);

        QTextCursor cellCursor = cell.firstCursorPosition();

        QTextBlockFormat blockFormat = cellCursor.blockFormat();
        blockFormat.setAlignment(
            tableColumnAlignment(separatorLine, column)
        );
        cellCursor.setBlockFormat(blockFormat);

        QTextCharFormat cellBase = base;
        cellBase.setForeground(QColor(uiTheme().textSoft));

        if (headerCell) {
            cellBase.setFontWeight(QFont::Bold);
        }

        insertInlineMarkdown(cellCursor, text, cellBase);
    };

    for (int column = 0; column < columns; ++column) {
        fillCell(
            0,
            column,
            column < header.size()
                ? header.at(column)
                : QString(),
            true
        );
    }

    for (int row = 0; row < rows.size(); ++row) {
        const QStringList &values = rows.at(row);

        for (int column = 0; column < columns; ++column) {
            fillCell(
                row + 1,
                column,
                column < values.size()
                    ? values.at(column)
                    : QString(),
                false
            );
        }
    }

    // 表格后重新开一个 block，后续段落继续写在卡片内。
    QTextCursor after = table->lastCursorPosition();
    after.movePosition(QTextCursor::Right);
    after.insertBlock();

    cursor = after;
}

} // namespace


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

    for (int index = 0; index < lines.size(); ++index) {
        const QString &line = lines.at(index);
        const QString trimmed = line.trimmed();

        // ``` 代码块开关
        if (trimmed.startsWith(QStringLiteral("```"))) {
            inCodeBlock = !inCodeBlock;
            continue;
        }

        if (inCodeBlock) {
            QTextBlockFormat codeBlock = cursor.blockFormat();
            codeBlock.setAlignment(Qt::AlignLeft);
            codeBlock.setIndent(0);
            codeBlock.setTopMargin(0);
            codeBlock.setBottomMargin(0);
            cursor.setBlockFormat(codeBlock);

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

        // GFM 表格：表头行 + 分隔行
        if (trimmed.contains(QChar('|')) &&
            index + 1 < lines.size() &&
            isTableSeparatorRow(lines.at(index + 1).trimmed())) {

            const QStringList header = splitTableRow(trimmed);
            const QStringList separators =
                splitTableRow(lines.at(index + 1).trimmed());

            if (!header.isEmpty() &&
                header.size() == separators.size()) {

                QList<QStringList> rows;
                int rowIndex = index + 2;

                while (rowIndex < lines.size()) {
                    const QString rowLine =
                        lines.at(rowIndex).trimmed();

                    if (rowLine.isEmpty() ||
                        !rowLine.contains(QChar('|'))) {
                        break;
                    }

                    rows.append(splitTableRow(rowLine));
                    ++rowIndex;
                }

                insertMarkdownTable(
                    cursor,
                    header,
                    lines.at(index + 1),
                    rows,
                    base
                );

                index = rowIndex - 1;
                continue;
            }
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

            QTextBlockFormat headingBlock = cursor.blockFormat();
            headingBlock.setAlignment(Qt::AlignLeft);
            headingBlock.setIndent(0);
            headingBlock.setTopMargin(8);
            headingBlock.setBottomMargin(4);
            cursor.setBlockFormat(headingBlock);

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
            QTextBlockFormat quoteBlock = cursor.blockFormat();
            quoteBlock.setAlignment(Qt::AlignLeft);
            quoteBlock.setIndent(1);
            quoteBlock.setTopMargin(2);
            quoteBlock.setBottomMargin(2);
            cursor.setBlockFormat(quoteBlock);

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

        // 列表缩进：保留前导空格层级（每 2 个空格一级，Tab 按 4 空格算）。
        int leadingSpaces = 0;
        int leadingIndex = 0;

        while (leadingIndex < line.size()) {
            if (line.at(leadingIndex) == QChar(' ')) {
                ++leadingSpaces;
            } else if (line.at(leadingIndex) == QChar('\t')) {
                leadingSpaces += 4;
            } else {
                break;
            }

            ++leadingIndex;
        }

        const int listLevel = qBound(0, leadingSpaces / 2, 4);

        // 有序列表 1. / 1)
        static const QRegularExpression orderedListPattern(
            QStringLiteral("^(\\d+)[.)]\\s+(.*)$")
        );

        const QRegularExpressionMatch orderedMatch =
            orderedListPattern.match(trimmed);

        if (orderedMatch.hasMatch()) {
            QTextBlockFormat listBlock = cursor.blockFormat();
            listBlock.setAlignment(Qt::AlignLeft);
            listBlock.setIndent(listLevel);
            listBlock.setTopMargin(2);
            listBlock.setBottomMargin(2);
            cursor.setBlockFormat(listBlock);

            cursor.insertText(
                orderedMatch.captured(1) + QStringLiteral(". "),
                base
            );

            insertInlineMarkdown(
                cursor,
                orderedMatch.captured(2),
                base
            );

            cursor.insertText(QStringLiteral("\n"), base);
            continue;
        }

        // 无序列表 - * +
        if (trimmed.startsWith(QStringLiteral("- ")) ||
            trimmed.startsWith(QStringLiteral("* ")) ||
            trimmed.startsWith(QStringLiteral("+ "))) {

            QTextBlockFormat listBlock = cursor.blockFormat();
            listBlock.setAlignment(Qt::AlignLeft);
            listBlock.setIndent(listLevel);
            listBlock.setTopMargin(2);
            listBlock.setBottomMargin(2);
            cursor.setBlockFormat(listBlock);

            cursor.insertText(
                QString(QChar(0x2022)) + QChar(' '),
                base
            );

            insertInlineMarkdown(cursor, trimmed.mid(2), base);
            cursor.insertText(QStringLiteral("\n"), base);
            continue;
        }

        // 普通段落
        QTextBlockFormat normalBlock = cursor.blockFormat();
        normalBlock.setAlignment(Qt::AlignLeft);
        normalBlock.setIndent(0);
        normalBlock.setTopMargin(0);
        normalBlock.setBottomMargin(0);
        cursor.setBlockFormat(normalBlock);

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

    if (!state.connected && !state.loggedIn) {
        ui.currentConversationLabel->setText("当前：未连接");
        ui.currentConversationLabel->setToolTip(QString());
        return;
    }

    QString title = state.currentConversationTitle;

    if (title.isEmpty()) {
        title = state.loggedIn
            ? QStringLiteral("未选择对话")
            : QStringLiteral("新对话");
    }

    QString fullText = QStringLiteral("当前：") + title;

    if (!state.connected) {
        fullText += QStringLiteral("（未连接）");
    }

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
    state.assistantFrame = nullptr;
    state.assistantText.clear();
}


namespace {

QString toolStatusText(const QString &status)
{
    if (status == QStringLiteral("running")) {
        return QStringLiteral("执行中...");
    }

    if (status == QStringLiteral("success")) {
        return QStringLiteral("完成");
    }

    if (status == QStringLiteral("timed_out")) {
        return QStringLiteral("超时");
    }

    if (status == QStringLiteral("denied")) {
        return QStringLiteral("已拒绝");
    }

    return QStringLiteral("失败");
}


// 把工具调用画成一张卡片（frame 外观由 insertCardFrame 负责）。
void drawToolCardFrame(
    QTextFrame *frame,
    const QString &name,
    const QString &command,
    bool engineSide,
    const QString &status,
    const QString &output,
    int exitCode,
    qint64 durationMs
)
{
    if (!frame) {
        return;
    }

    clearFrameContents(frame);

    QTextCursor cursor(frame);

    QTextCharFormat mutedFormat;
    mutedFormat.setForeground(QColor(uiTheme().textMuted));
    mutedFormat.setFontPointSize(9);

    QTextCharFormat nameFormat;
    nameFormat.setForeground(QColor(uiTheme().warning));
    nameFormat.setFontWeight(QFont::Bold);
    nameFormat.setFontPointSize(10);

    QTextCharFormat statusFormat = mutedFormat;
    statusFormat.setFontWeight(QFont::Bold);

    if (status == QStringLiteral("running")) {
        statusFormat.setForeground(QColor(uiTheme().warning));
    } else if (status == QStringLiteral("success")) {
        statusFormat.setForeground(QColor(uiTheme().accentHover));
    } else if (status == QStringLiteral("failed") ||
               status == QStringLiteral("timed_out") ||
               status == QStringLiteral("denied")) {
        statusFormat.setForeground(QColor(uiTheme().error));
    }

    cursor.insertText(
        engineSide
            ? QStringLiteral("引擎执行 · ")
            : QStringLiteral("客户端执行 · "),
        mutedFormat
    );
    cursor.insertText(name, nameFormat);
    cursor.insertText(QStringLiteral("   "), mutedFormat);
    cursor.insertText(
        QStringLiteral("[") + toolStatusText(status) + QStringLiteral("]"),
        statusFormat
    );

    if (!command.isEmpty()) {
        cursor.insertBlock();

        QTextBlockFormat commandBlock = cursor.blockFormat();
        commandBlock.setTopMargin(4);
        cursor.setBlockFormat(commandBlock);

        QTextCharFormat commandFormat;
        commandFormat.setFontFamilies({QStringLiteral("Consolas")});
        commandFormat.setForeground(QColor(uiTheme().text));
        commandFormat.setBackground(QColor(uiTheme().codeBg));

        cursor.insertText(
            engineSide
                ? QStringLiteral("参数: ")
                : QStringLiteral("$ "),
            mutedFormat
        );
        cursor.insertText(command, commandFormat);
    }

    QString displayOutput = output;

    // 界面只显示尾部，避免超长输出拖慢 QTextEdit。
    if (displayOutput.size() > 8000) {
        displayOutput = displayOutput.right(8000);
        displayOutput.prepend(
            QStringLiteral("...[仅显示尾部 8000 字符]\n")
        );
    }

    if (!displayOutput.isEmpty()) {
        cursor.insertBlock();
        cursor.insertText(QStringLiteral("输出:"), mutedFormat);
        cursor.insertBlock();

        QTextCharFormat outputFormat;
        outputFormat.setFontFamilies({QStringLiteral("Consolas")});
        outputFormat.setForeground(QColor(uiTheme().codeText));

        const QStringList lines = displayOutput.split(QChar('\n'));

        for (const QString &line : lines) {
            cursor.insertText(line, outputFormat);
            cursor.insertText(QStringLiteral("\n"), mutedFormat);
        }
    }

    if (status != QStringLiteral("running")) {
        cursor.insertBlock();

        QTextCharFormat footerFormat = mutedFormat;
        footerFormat.setForeground(QColor(
            status == QStringLiteral("success")
                ? uiTheme().accentHover
                : uiTheme().textMuted
        ));

        cursor.insertText(
            engineSide
                ? QStringLiteral("耗时 %1ms").arg(durationMs)
                : QStringLiteral("exit=%1  %2ms")
                    .arg(exitCode)
                    .arg(durationMs),
            footerFormat
        );
    }
}


// 从 displayMessages 里的一条 tool 记录重建工具卡片（主题切换时用）。
QTextFrame *appendToolRecordCard(
    QTextEdit *chatView,
    const QJsonObject &record
)
{
    QTextFrame *frame = insertCardFrame(chatView, false, true);

    drawToolCardFrame(
        frame,
        record.value("name").toString(),
        record.value("command").toString(),
        record.value("engine_side").toBool(false),
        record.value("status").toString("success"),
        record.value("output").toString(),
        record.value("exit_code").toInt(-1),
        static_cast<qint64>(
            record.value("duration_ms").toDouble(0)
        )
    );

    return frame;
}


void appendNoticeBlock(
    QTextEdit *chatView,
    const QString &text,
    const QString &color
)
{
    if (!chatView) {
        return;
    }

    QTextCursor cursor(chatView->document());

    cursor.movePosition(QTextCursor::End);

    QTextBlockFormat blockFormat;

    blockFormat.setTopMargin(10);
    blockFormat.setBottomMargin(10);

    cursor.insertBlock(blockFormat);

    QTextCharFormat format;

    format.setForeground(QColor(color));
    format.setFontPointSize(9);

    cursor.insertText(text, format);

    chatView->setTextCursor(cursor);
    chatView->ensureCursorVisible();
}

} // namespace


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
    resetToolRenderState(state);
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
            beginAssistant(ui.chatView, state);

            state.assistantText = content;

            renderAssistant(
                ui.chatView,
                state,
                message.value("usage").toObject()
            );

            finalizeAssistant(ui.chatView, state);
        } else if (role == "tool") {
            appendToolRecordCard(ui.chatView, message);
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
    BackendState &state,
    const QJsonObject &usage
)
{
    if (!chatView) {
        return;
    }

    // 用户正在往上翻时，不强行把滚动条拉到底部。
    // 必须在创建/修改卡片之前测量，避免新卡片高度影响判断。
    QScrollBar *scrollBar = chatView->verticalScrollBar();
    const bool wasAtBottom =
        scrollBar->maximum() - scrollBar->value()
        <= kBottomScrollTolerance;
    const int previousScrollValue = scrollBar->value();

    // 真正有内容时才建卡片：避免模型还没输出就报错时留下空卡片。
    if (!state.assistantFrame) {
        state.assistantFrame = insertCardFrame(
            chatView,
            false,
            false
        );

        if (!state.assistantFrame) {
            return;
        }

        state.assistantActive = true;
    }

    chatView->setUpdatesEnabled(false);

    clearFrameContents(state.assistantFrame);

    QTextCursor cursor(state.assistantFrame);

    insertRoleLabel(cursor, false);

    QTextBlockFormat contentBlock;
    contentBlock.setAlignment(Qt::AlignLeft);
    contentBlock.setIndent(0);
    contentBlock.setTopMargin(2);
    contentBlock.setBottomMargin(0);

    cursor.insertBlock(contentBlock);

    // 正文（Markdown）
    insertMarkdown(cursor, state.assistantText);

    if (!usage.isEmpty()) {
        insertUsageBlock(cursor, usage);
    }

    chatView->setTextCursor(cursor);
    chatView->setUpdatesEnabled(true);

    if (wasAtBottom) {
        chatView->ensureCursorVisible();
        scrollBar->setValue(scrollBar->maximum());
    } else {
        scrollBar->setValue(
            qMin(previousScrollValue, scrollBar->maximum())
        );
    }
}


void finalizeAssistant(
    QTextEdit *chatView,
    BackendState &state
)
{
    Q_UNUSED(chatView);

    if (!state.assistantActive) {
        return;
    }

    if (state.renderTimer) {
        state.renderTimer->stop();
    }

    state.renderDirty = false;
    state.assistantActive = false;
    state.assistantFrame = nullptr;
    state.assistantText.clear();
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
        state.renderTimer->setInterval(
            ClientConfig::kAssistantRenderIntervalMs
        );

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

    state.assistantActive = true;
    state.assistantText.clear();
    state.renderDirty = false;
    state.assistantFrame = nullptr;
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

    appendNoticeBlock(ui.chatView, text, color);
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

    QTextFrame *frame = insertCardFrame(ui.chatView, true, false);

    if (!frame) {
        return;
    }

    QTextCursor cursor(frame);

    insertRoleLabel(cursor, true);

    QTextBlockFormat contentBlock;
    contentBlock.setAlignment(Qt::AlignLeft);
    contentBlock.setIndent(0);
    contentBlock.setTopMargin(2);
    contentBlock.setBottomMargin(0);

    cursor.insertBlock(contentBlock);

    // 用户输入同样走 Markdown 渲染（表格、列表都支持）。
    insertMarkdown(cursor, text);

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

    appendNoticeBlock(
        chatView,
        QStringLiteral("失败：") + message,
        uiTheme().error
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


// 重绘当前活动工具卡片。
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

    if (!ts.frame || state.activeToolCallId != callId) {
        return;
    }

    QScrollBar *scrollBar = chatView->verticalScrollBar();
    const bool wasAtBottom =
        scrollBar->maximum() - scrollBar->value()
        <= kBottomScrollTolerance;
    const int previousScrollValue = scrollBar->value();

    chatView->setUpdatesEnabled(false);

    drawToolCardFrame(
        ts.frame,
        ts.name,
        ts.command,
        ts.engineSide,
        ts.status,
        ts.output,
        ts.exitCode,
        ts.durationMs
    );

    QTextCursor viewCursor(chatView->document());
    viewCursor.setPosition(ts.frame->lastPosition());
    chatView->setTextCursor(viewCursor);
    chatView->setUpdatesEnabled(true);

    if (wasAtBottom) {
        chatView->ensureCursorVisible();
        scrollBar->setValue(scrollBar->maximum());
    } else {
        scrollBar->setValue(
            qMin(previousScrollValue, scrollBar->maximum())
        );
    }
}


void beginToolCallBlock(
    const BackendUiRefs &ui,
    BackendState &state,
    const QString &callId,
    const QString &name,
    const QJsonObject &args,
    bool engineSide
)
{
    if (!ui.chatView || callId.isEmpty()) {
        return;
    }

    // 插入工具卡片前先记录是否在底部，避免新卡片高度影响判断。
    QScrollBar *scrollBar = ui.chatView->verticalScrollBar();
    const bool wasAtBottom =
        scrollBar->maximum() - scrollBar->value()
        <= kBottomScrollTolerance;

    // UI-only：工具调用前，模型可能已经输出了一段说明文字。
    // 先把这段文字记入本地展示记录，切换主题重建聊天区时不会丢。
    if (state.assistantActive &&
        !state.assistantText.trimmed().isEmpty()) {
        QJsonObject record;

        record.insert("role", QStringLiteral("assistant"));
        record.insert("content", state.assistantText);

        state.displayMessages.append(record);
    }

    // 工具调用开始前，先结束正在流式输出的助手回答块。
    finalizeAssistant(ui.chatView, state);

    ToolRenderState ts;

    ts.name = name;
    ts.command = args.value("command").toString();
    ts.engineSide = engineSide;
    ts.status = "running";
    ts.output.clear();
    ts.frame = insertCardFrame(ui.chatView, false, true);

    state.toolBlocks.insert(callId, ts);
    state.activeToolCallId = callId;
    state.toolRenderDirty = false;
    state.toolRenderCallId = callId;

    renderToolBlock(ui.chatView, state, callId);

    if (wasAtBottom) {
        ui.chatView->ensureCursorVisible();
        scrollBar->setValue(scrollBar->maximum());
    }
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
        state.toolRenderTimer->setInterval(
            ClientConfig::kToolRenderIntervalMs
        );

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

        if (ts.frame) {
            drawToolCardFrame(
                ts.frame,
                ts.name,
                ts.command,
                ts.engineSide,
                ts.status,
                ts.output,
                ts.exitCode,
                ts.durationMs
            );

            QTextCursor viewCursor(ui.chatView->document());
            viewCursor.setPosition(ts.frame->lastPosition());
            ui.chatView->setTextCursor(viewCursor);
            ui.chatView->ensureCursorVisible();
        }

        state.activeToolCallId.clear();
    }

    ts.finished = true;

    // UI-only：把工具卡片的最终状态写入本地展示记录，
    // 这样切换主题重建聊天区时工具卡片不会消失。
    if (!ts.recorded) {
        QJsonObject record;

        record.insert("role", QStringLiteral("tool"));
        record.insert("name", ts.name);
        record.insert("command", ts.command);
        record.insert("engine_side", ts.engineSide);
        record.insert("status", ts.status);
        record.insert("output", ts.output);
        record.insert("exit_code", ts.exitCode);
        record.insert(
            "duration_ms",
            static_cast<double>(ts.durationMs)
        );

        state.displayMessages.append(record);
        ts.recorded = true;
    }
}
