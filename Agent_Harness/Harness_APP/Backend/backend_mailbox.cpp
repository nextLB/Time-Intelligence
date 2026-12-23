#include "backend_mailbox.h"

#include "backend_transport.h"
#include "ui_theme.h"

#include <QAbstractItemView>
#include <QColor>
#include <QFont>
#include <QFontMetrics>
#include <QHBoxLayout>
#include <QJsonArray>
#include <QJsonDocument>
#include <QJsonValue>
#include <QLabel>
#include <QListWidget>
#include <QListWidgetItem>
#include <QModelIndex>
#include <QPainter>
#include <QPen>
#include <QPushButton>
#include <QSplitter>
#include <QStyle>
#include <QStyleOptionViewItem>
#include <QStyledItemDelegate>
#include <QTextBrowser>
#include <QVBoxLayout>
#include <QWidget>

#include <utility>


namespace {

enum MailboxItemRole
{
    EventIdRole = Qt::UserRole,
    ReadRole,
    TitleRole,
    LabelRole,
    TimeRole
};


QString escapeHtml(const QString &text)
{
    return text.toHtmlEscaped();
}


QString escapeHtmlMultiline(const QString &text)
{
    QString escaped = text.toHtmlEscaped();
    escaped.replace("\r\n", "\n");
    escaped.replace("\n", "<br/>");
    return escaped;
}


QString jsonValueToText(const QJsonValue &value)
{
    if (value.isString()) {
        return value.toString();
    }

    if (value.isBool()) {
        return value.toBool() ? "true" : "false";
    }

    if (value.isDouble()) {
        const double number = value.toDouble();

        if (number == static_cast<double>(static_cast<qint64>(number))) {
            return QString::number(static_cast<qint64>(number));
        }

        return QString::number(number);
    }

    if (value.isArray()) {
        return QString::fromUtf8(
            QJsonDocument(value.toArray()).toJson(QJsonDocument::Compact)
        );
    }

    if (value.isObject()) {
        return QString::fromUtf8(
            QJsonDocument(value.toObject()).toJson(QJsonDocument::Compact)
        );
    }

    return "";
}


QString nonEmptyText(const QJsonValue &value, const QString &fallback = "")
{
    const QString text = jsonValueToText(value).trimmed();
    return text.isEmpty() ? fallback : text;
}


// 类似 QQ 邮箱的邮件列表行：
// 未读圆点 + 标题（未读加粗）+ 右侧时间 + 次行事件类型 + 底部分隔线。
class MailboxItemDelegate final : public QStyledItemDelegate
{
public:
    explicit MailboxItemDelegate(QObject *parent = nullptr)
        : QStyledItemDelegate(parent)
    {
    }

    QSize sizeHint(
        const QStyleOptionViewItem &option,
        const QModelIndex &index
    ) const override
    {
        Q_UNUSED(option);
        Q_UNUSED(index);
        return QSize(260, 68);
    }

    void paint(
        QPainter *painter,
        const QStyleOptionViewItem &option,
        const QModelIndex &index
    ) const override
    {
        painter->save();
        painter->setRenderHint(QPainter::Antialiasing, true);

        const ThemeColors &colors = themeColors(currentTheme());
        const QRect rowRect = option.rect;
        const bool selected =
            (option.state & QStyle::State_Selected) != 0;
        const bool hovered =
            (option.state & QStyle::State_MouseOver) != 0;
        const bool unread = !index.data(ReadRole).toBool();
        const bool active = selected || hovered;

        if (active) {
            painter->setPen(Qt::NoPen);
            painter->setBrush(
                QColor(selected ? colors.selectionBg : colors.surfaceAlt)
            );
            painter->drawRoundedRect(
                QRectF(rowRect).adjusted(4, 1, -4, -1),
                8,
                8
            );
        }

        const int left = rowRect.left() + 14;
        const int right = rowRect.right() - 14;
        const int dotSize = 8;
        const int dotX = left;
        const int titleLeft = left + dotSize + 8;
        const int titleTop = rowRect.top() + 8;
        const int titleHeight = 24;

        if (unread) {
            painter->setPen(Qt::NoPen);
            painter->setBrush(QColor(colors.accent));
            painter->drawEllipse(
                QRectF(dotX, titleTop + 8.0, dotSize, dotSize)
            );
        }

        QFont titleFont = option.font;
        titleFont.setPixelSize(14);
        titleFont.setBold(unread);

        QFont smallFont = option.font;
        smallFont.setPixelSize(12);

        const QString time = index.data(TimeRole).toString().trimmed();
        const QFontMetrics timeMetrics(smallFont);
        const int timeWidth = qMin(
            130,
            timeMetrics.horizontalAdvance(time) + 4
        );
        const int timeLeft = right - timeWidth;

        if (!time.isEmpty()) {
            painter->setFont(smallFont);
            painter->setPen(
                QColor(selected ? colors.textSoft : colors.textMuted)
            );
            painter->drawText(
                QRect(timeLeft, titleTop, timeWidth, titleHeight),
                Qt::AlignRight | Qt::AlignVCenter,
                time
            );
        }

        QString title = index.data(TitleRole).toString().trimmed();

        if (title.isEmpty()) {
            title = QStringLiteral("钉钉审批待办");
        }

        const int titleWidth = qMax(20, timeLeft - titleLeft - 8);
        const QFontMetrics titleMetrics(titleFont);
        const QString elidedTitle = titleMetrics.elidedText(
            title,
            Qt::ElideRight,
            titleWidth
        );

        painter->setFont(titleFont);
        painter->setPen(
            QColor(
                (unread || selected) ? colors.text : colors.textMuted
            )
        );
        painter->drawText(
            QRect(titleLeft, titleTop, titleWidth, titleHeight),
            Qt::AlignLeft | Qt::AlignVCenter,
            elidedTitle
        );

        const QString label = index.data(LabelRole).toString().trimmed();

        if (!label.isEmpty()) {
            const QFontMetrics smallMetrics(smallFont);
            const int labelWidth = qMax(20, right - titleLeft);
            const QString elidedLabel = smallMetrics.elidedText(
                label,
                Qt::ElideRight,
                labelWidth
            );

            painter->setFont(smallFont);
            painter->setPen(
                QColor(
                    (unread || selected)
                        ? colors.textSoft
                        : colors.textMuted
                )
            );
            painter->drawText(
                QRect(titleLeft, rowRect.top() + 34, labelWidth, 22),
                Qt::AlignLeft | Qt::AlignVCenter,
                elidedLabel
            );
        }

        const int rowCount = index.model() != nullptr
            ? index.model()->rowCount()
            : 0;

        if (index.row() + 1 < rowCount) {
            painter->setPen(QPen(QColor(colors.borderSoft), 1));
            painter->drawLine(
                QPoint(rowRect.left() + 12, rowRect.bottom()),
                QPoint(rowRect.right() - 12, rowRect.bottom())
            );
        }

        painter->restore();
    }
};

}


MailboxDialog::MailboxDialog(
    QWidget *parent,
    std::function<void(const QJsonObject &)> sender
)
    : QDialog(parent)
    , m_send(std::move(sender))
{
    setObjectName("mailboxDialog");
    setWindowTitle("钉钉信箱");
    resize(1080, 740);

    auto *root = new QVBoxLayout(this);

    auto *topRow = new QHBoxLayout();
    auto *title = new QLabel("钉钉信箱", this);
    title->setObjectName("mailboxTitle");
    m_statusLabel = new QLabel(this);
    m_statusLabel->setObjectName("mailboxStatusLabel");

    auto *refreshButton = new QPushButton("刷新", this);
    refreshButton->setObjectName("mailboxRefreshButton");
    m_markAllButton = new QPushButton("全部已读", this);
    m_markAllButton->setObjectName("mailboxMarkAllButton");
    m_deleteButton = new QPushButton("删除选中", this);
    m_deleteButton->setObjectName("mailboxDeleteButton");

    topRow->addWidget(title);
    topRow->addSpacing(14);
    topRow->addWidget(m_statusLabel, 1);
    topRow->addWidget(refreshButton);
    topRow->addWidget(m_markAllButton);
    topRow->addWidget(m_deleteButton);
    root->addLayout(topRow);

    auto *splitter = new QSplitter(Qt::Horizontal, this);
    splitter->setObjectName("mailboxSplitter");
    splitter->setChildrenCollapsible(false);
    splitter->setHandleWidth(1);

    auto *leftWidget = new QWidget(splitter);
    auto *left = new QVBoxLayout(leftWidget);
    left->setContentsMargins(0, 0, 0, 0);
    left->setSpacing(8);

    auto *listHeader = new QLabel("审批提醒邮件", leftWidget);
    listHeader->setObjectName("mailboxSectionLabel");
    left->addWidget(listHeader);

    m_messageList = new QListWidget(leftWidget);
    m_messageList->setObjectName("mailboxList");
    m_messageList->setSelectionMode(QAbstractItemView::SingleSelection);
    m_messageList->setHorizontalScrollBarPolicy(Qt::ScrollBarAlwaysOff);
    m_messageList->setVerticalScrollMode(QAbstractItemView::ScrollPerPixel);
    m_messageList->setMouseTracking(true);
    m_messageList->viewport()->setAttribute(Qt::WA_Hover, true);
    m_messageList->setUniformItemSizes(true);
    m_messageList->setSpacing(0);
    m_messageList->setItemDelegate(
        new MailboxItemDelegate(m_messageList)
    );
    left->addWidget(m_messageList, 1);

    auto *rightWidget = new QWidget(splitter);
    auto *right = new QVBoxLayout(rightWidget);
    right->setContentsMargins(0, 0, 0, 0);
    right->setSpacing(8);

    auto *detailHeader = new QLabel("邮件详情", rightWidget);
    detailHeader->setObjectName("mailboxSectionLabel");
    right->addWidget(detailHeader);

    m_detailView = new QTextBrowser(rightWidget);
    m_detailView->setObjectName("mailboxDetailView");
    m_detailView->setOpenLinks(false);
    m_detailView->setPlaceholderText("请选择一封邮件查看详情");
    right->addWidget(m_detailView, 1);

    splitter->addWidget(leftWidget);
    splitter->addWidget(rightWidget);
    splitter->setStretchFactor(0, 0);
    splitter->setStretchFactor(1, 1);
    splitter->setSizes(QList<int>{320, 700});
    root->addWidget(splitter, 1);

    auto *closeButton = new QPushButton("关闭", this);
    closeButton->setObjectName("mailboxCloseButton");
    root->addWidget(closeButton, 0, Qt::AlignRight);

    connect(refreshButton, &QPushButton::clicked, this, [this]() {
        requestList();
    });
    connect(m_markAllButton, &QPushButton::clicked, this, [this]() {
        markAllRead();
    });
    connect(m_deleteButton, &QPushButton::clicked, this, [this]() {
        deleteSelected();
    });
    connect(closeButton, &QPushButton::clicked, this, &QDialog::hide);

    connect(
        m_messageList,
        &QListWidget::itemClicked,
        this,
        [this](QListWidgetItem *item) {
            if (item == nullptr) {
                return;
            }

            const QString eventId =
                item->data(EventIdRole).toString();

            if (eventId.isEmpty()) {
                return;
            }

            m_selectedEventId = eventId;
            const QJsonObject meta = m_items.value(eventId);

            if (!meta.value("read").toBool(true)) {
                markRead(eventId);
            }

            requestDetail(eventId);
        }
    );
}


void MailboxDialog::setStatusText(const QString &text)
{
    if (m_statusLabel != nullptr) {
        m_statusLabel->setText(text);
    }
}


void MailboxDialog::requestRefresh()
{
    requestList();
}


void MailboxDialog::reset()
{
    m_items.clear();
    m_selectedEventId.clear();

    if (m_messageList != nullptr) {
        m_messageList->clear();
    }

    if (m_detailView != nullptr) {
        m_detailView->clear();
    }

    setStatusText("");
}


void MailboxDialog::requestList()
{
    setStatusText("正在加载钉钉信箱…");
    m_send(makeMailboxListRequest(50, 0, false));
}


void MailboxDialog::requestDetail(const QString &eventId)
{
    m_selectedEventId = eventId;

    if (m_detailView != nullptr) {
        m_detailView->setHtml("<p>正在加载邮件详情…</p>");
    }

    m_send(makeMailboxDetailRequest(eventId));
}


void MailboxDialog::markRead(const QString &eventId)
{
    m_send(makeMailboxMarkReadRequest(eventId));
}


void MailboxDialog::markAllRead()
{
    m_send(makeMailboxMarkAllReadRequest());
}


void MailboxDialog::deleteSelected()
{
    if (m_selectedEventId.isEmpty()) {
        setStatusText("请先选择一封邮件");
        return;
    }

    m_send(makeMailboxDeleteRequest(m_selectedEventId));
}


void MailboxDialog::handleServerEvent(const QJsonObject &event)
{
    const QString type = event.value("type").toString();

    if (type == "mailbox_list_result") {
        applyList(event);
    } else if (type == "mailbox_detail_result") {
        applyDetail(event);
    } else if (type == "mailbox_updated") {
        applyUpdated(event);
    } else if (type == "mailbox_error") {
        applyError(event);
    }
}


void MailboxDialog::refreshItemDisplay(const QString &eventId)
{
    QListWidgetItem *item = findItemByEventId(eventId);

    if (item == nullptr) {
        return;
    }

    const QJsonObject meta = m_items.value(eventId);

    item->setData(ReadRole, meta.value("read").toBool(false));
    item->setData(TitleRole, meta.value("title").toString());
    item->setData(LabelRole, meta.value("changeLabel").toString());
    item->setData(TimeRole, meta.value("receivedAtText").toString());

    if (m_messageList != nullptr) {
        m_messageList->viewport()->update();
    }
}


QListWidgetItem *MailboxDialog::findItemByEventId(
    const QString &eventId
) const
{
    if (m_messageList == nullptr || eventId.isEmpty()) {
        return nullptr;
    }

    for (int index = 0; index < m_messageList->count(); ++index) {
        QListWidgetItem *item = m_messageList->item(index);

        if (item != nullptr
            && item->data(EventIdRole).toString() == eventId) {
            return item;
        }
    }

    return nullptr;
}


void MailboxDialog::applyList(const QJsonObject &event)
{
    const QJsonArray items = event.value("items").toArray();
    const QString previousSelected = m_selectedEventId;

    m_items.clear();

    if (m_messageList != nullptr) {
        m_messageList->clear();
    }

    for (const QJsonValue &value : items) {
        if (!value.isObject()) {
            continue;
        }

        const QJsonObject item = value.toObject();
        const QString eventId = item.value("eventId").toString().trimmed();

        if (eventId.isEmpty()) {
            continue;
        }

        m_items.insert(eventId, item);

        auto *listItem = new QListWidgetItem();

        listItem->setData(EventIdRole, eventId);
        listItem->setData(ReadRole, item.value("read").toBool(false));
        listItem->setData(TitleRole, item.value("title").toString());
        listItem->setData(LabelRole, item.value("changeLabel").toString());
        listItem->setData(TimeRole, item.value("receivedAtText").toString());
        listItem->setToolTip(item.value("title").toString());

        if (m_messageList != nullptr) {
            m_messageList->addItem(listItem);
        }
    }

    if (m_messageList != nullptr) {
        m_messageList->viewport()->update();
    }

    const int unread = event.value("unreadCount").toInt(0);
    const int total = event.value("total").toInt(
        static_cast<int>(items.size())
    );
    const QString staffName = event.value("staffName").toString().trimmed();

    QString status;

    if (total <= 0) {
        status = "信箱是空的";
    } else {
        status = QString("共 %1 条 · 未读 %2 条").arg(total).arg(unread);
    }

    if (!staffName.isEmpty()) {
        status = QString("钉钉账号：%1 · ").arg(staffName) + status;
    }

    setStatusText(status);

    if (!previousSelected.isEmpty()
        && m_items.contains(previousSelected)) {
        QListWidgetItem *item = findItemByEventId(previousSelected);

        if (item != nullptr && m_messageList != nullptr) {
            m_messageList->setCurrentItem(item);
        }
    } else if (!previousSelected.isEmpty()) {
        m_selectedEventId.clear();
    }
}


QString MailboxDialog::renderDetailHtml(
    const QJsonObject &item,
    const QJsonObject &detail,
    const QString &detailError,
    bool detailPending
)
{
    const ThemeColors &colors = themeColors(currentTheme());

    auto metaRow = [&colors](
        const QString &label,
        const QString &value
    ) -> QString {
        if (value.trimmed().isEmpty()) {
            return QString();
        }

        return QString(
            "<tr>"
            "<td width=\"96\" valign=\"top\" "
            "style=\"padding:4px 10px 4px 0; color:%1; font-size:12px;\">"
            "%2"
            "</td>"
            "<td valign=\"top\" "
            "style=\"padding:4px 0; color:%3; font-size:12px;\">"
            "%4"
            "</td>"
            "</tr>"
        ).arg(
            colors.textMuted,
            escapeHtml(label),
            colors.textSoft,
            escapeHtmlMultiline(value)
        );
    };

    QString html;

    const QString itemTitle = nonEmptyText(
        item.value("title"),
        "钉钉审批待办"
    );
    const QString detailTitle = nonEmptyText(detail.value("title"));

    const QString title = detailTitle.isEmpty()
        ? itemTitle
        : detailTitle;
    const QString label = nonEmptyText(item.value("changeLabel"));
    const QString receivedAt = nonEmptyText(
        item.value("receivedAtText")
    );

    html += QString(
        "<div style=\"font-size:19px; font-weight:600; color:%1;\">"
        "%2"
        "</div>"
    ).arg(colors.text, escapeHtml(title));

    QString subline;

    if (!label.isEmpty()) {
        subline += QString(
            "<span style=\"color:%1; font-weight:600;\">%2</span>"
        ).arg(colors.accent, escapeHtml(label));
    }

    if (!receivedAt.isEmpty()) {
        if (!subline.isEmpty()) {
            subline += "&nbsp;&nbsp;·&nbsp;&nbsp;";
        }

        subline += QString(
            "<span style=\"color:%1;\">%2</span>"
        ).arg(colors.textMuted, escapeHtml(receivedAt));
    }

    if (!subline.isEmpty()) {
        html += QString(
            "<div style=\"margin-top:6px; font-size:12px;\">%1</div>"
        ).arg(subline);
    }

    QString metaHtml;

    metaHtml += metaRow("监控账号", nonEmptyText(item.value("staffId")));
    metaHtml += metaRow(
        "实例 ID",
        nonEmptyText(item.value("processInstanceId"))
    );
    metaHtml += metaRow("任务 ID", nonEmptyText(item.value("taskId")));

    if (!metaHtml.isEmpty()) {
        html += "<table width=\"100%\" cellspacing=\"0\" cellpadding=\"0\" "
                "style=\"margin-top:12px; border-collapse:collapse;\">";
        html += metaHtml;
        html += "</table>";
    }

    if (!detail.isEmpty()) {
        html += QString(
            "<div style=\"margin-top:12px; font-size:12px; color:%1;\">"
            "────────────────────────────────────────"
            "</div>"
        ).arg(colors.borderSoft);

        QString detailMeta;

        detailMeta += metaRow(
            "审批状态",
            nonEmptyText(detail.value("statusLabel"))
        );
        detailMeta += metaRow(
            "审批结果",
            nonEmptyText(detail.value("resultLabel"))
        );
        detailMeta += metaRow(
            "发起人",
            nonEmptyText(detail.value("originatorUserId"))
        );
        detailMeta += metaRow(
            "发起部门",
            nonEmptyText(detail.value("originatorDeptName"))
        );
        detailMeta += metaRow(
            "创建时间",
            nonEmptyText(detail.value("createTime"))
        );
        detailMeta += metaRow(
            "完成时间",
            nonEmptyText(detail.value("finishTime"))
        );

        if (!detailMeta.isEmpty()) {
            html += "<table width=\"100%\" cellspacing=\"0\" cellpadding=\"0\" "
                    "style=\"margin-top:8px; border-collapse:collapse;\">";
            html += detailMeta;
            html += "</table>";
        }

        const QString cellBorder = QString(
            "border:1px solid %1;"
        ).arg(colors.tableBorder);

        const QJsonArray formValues =
            detail.value("formComponentValues").toArray();

        if (!formValues.isEmpty()) {
            html += QString(
                "<div style=\"margin-top:16px; margin-bottom:6px; "
                "font-size:14px; font-weight:600; color:%1;\">"
                "表单字段"
                "</div>"
            ).arg(colors.text);

            html += "<table width=\"100%\" cellspacing=\"0\" "
                    "cellpadding=\"7\" style=\"border-collapse:collapse;\">";
            html += QString(
                "<tr>"
                "<td width=\"120\" style=\"background-color:%1; "
                "color:%2; font-weight:600; font-size:12px; %3\">字段</td>"
                "<td style=\"background-color:%1; "
                "color:%2; font-weight:600; font-size:12px; %3\">值</td>"
                "</tr>"
            ).arg(colors.tableHeaderBg, colors.text, cellBorder);

            for (const QJsonValue &value : formValues) {
                if (!value.isObject()) {
                    continue;
                }

                const QJsonObject field = value.toObject();
                const QString name = nonEmptyText(field.value("name"));
                const QString fieldValue = nonEmptyText(
                    field.value("value"),
                    "—"
                );

                html += QString(
                    "<tr>"
                    "<td valign=\"top\" style=\"color:%1; font-size:12px; %2\">"
                    "<b>%3</b>"
                    "</td>"
                    "<td valign=\"top\" style=\"color:%4; font-size:12px; %2\">"
                    "%5"
                    "</td>"
                    "</tr>"
                ).arg(
                    colors.textSoft,
                    cellBorder,
                    escapeHtml(name),
                    colors.textSoft,
                    escapeHtmlMultiline(fieldValue)
                );
            }

            html += "</table>";
        }

        const QJsonArray tasks = detail.value("tasks").toArray();

        if (!tasks.isEmpty()) {
            html += QString(
                "<div style=\"margin-top:16px; margin-bottom:6px; "
                "font-size:14px; font-weight:600; color:%1;\">"
                "审批任务"
                "</div>"
            ).arg(colors.text);

            html += "<table width=\"100%\" cellspacing=\"0\" "
                    "cellpadding=\"7\" style=\"border-collapse:collapse;\">";
            html += QString(
                "<tr>"
                "<td style=\"background-color:%1; color:%2; "
                "font-weight:600; font-size:12px; %3\">任务 ID</td>"
                "<td style=\"background-color:%1; color:%2; "
                "font-weight:600; font-size:12px; %3\">状态</td>"
                "<td style=\"background-color:%1; color:%2; "
                "font-weight:600; font-size:12px; %3\">结果</td>"
                "<td style=\"background-color:%1; color:%2; "
                "font-weight:600; font-size:12px; %3\">创建时间</td>"
                "</tr>"
            ).arg(colors.tableHeaderBg, colors.text, cellBorder);

            for (const QJsonValue &value : tasks) {
                if (!value.isObject()) {
                    continue;
                }

                const QJsonObject task = value.toObject();

                html += QString(
                    "<tr>"
                    "<td style=\"color:%1; font-size:12px; %2\">%3</td>"
                    "<td style=\"color:%1; font-size:12px; %2\">%4</td>"
                    "<td style=\"color:%1; font-size:12px; %2\">%5</td>"
                    "<td style=\"color:%1; font-size:12px; %2\">%6</td>"
                    "</tr>"
                ).arg(
                    colors.textSoft,
                    cellBorder,
                    escapeHtml(nonEmptyText(task.value("taskId"), "—")),
                    escapeHtml(nonEmptyText(task.value("statusLabel"), "—")),
                    escapeHtml(nonEmptyText(task.value("resultLabel"), "—")),
                    escapeHtml(nonEmptyText(task.value("createTime"), "—"))
                );
            }

            html += "</table>";
        }
    } else if (!detailError.trimmed().isEmpty()) {
        html += QString(
            "<div style=\"margin-top:14px; font-size:13px; color:%1;\">"
            "<b>详情获取失败：</b>%2"
            "</div>"
        ).arg(colors.error, escapeHtmlMultiline(detailError));
    } else if (detailPending) {
        html += QString(
            "<div style=\"margin-top:14px; font-size:13px; color:%1;\">"
            "表单详情暂未获取，请稍后重新打开该邮件。"
            "</div>"
        ).arg(colors.textMuted);
    } else {
        html += QString(
            "<div style=\"margin-top:14px; font-size:13px; color:%1;\">"
            "暂无表单详情。"
            "</div>"
        ).arg(colors.textMuted);
    }

    return html;
}


void MailboxDialog::applyDetail(const QJsonObject &event)
{
    const QJsonObject item = event.value("item").toObject();
    const QString eventId = item.value("eventId").toString().trimmed();

    if (!eventId.isEmpty() && eventId != m_selectedEventId) {
        return;
    }

    const QJsonObject detail = event.value("detail").toObject();
    const QString detailError = event.value("detailError").toString();
    const bool detailPending = event.value("detailPending").toBool(false);

    if (!eventId.isEmpty() && m_items.contains(eventId)
        && item.contains("read")) {
        QJsonObject meta = m_items.value(eventId);
        meta.insert("read", item.value("read"));
        m_items.insert(eventId, meta);
        refreshItemDisplay(eventId);
    }

    if (m_detailView != nullptr) {
        m_detailView->setHtml(
            renderDetailHtml(item, detail, detailError, detailPending)
        );
    }
}


void MailboxDialog::applyUpdated(const QJsonObject &event)
{
    const QString action = event.value("action").toString();
    const QJsonArray eventIds = event.value("eventIds").toArray();

    if (action == "mark_read") {
        for (const QJsonValue &value : eventIds) {
            const QString eventId = value.toString().trimmed();

            if (eventId.isEmpty() || !m_items.contains(eventId)) {
                continue;
            }

            QJsonObject meta = m_items.value(eventId);
            meta.insert("read", true);
            m_items.insert(eventId, meta);
            refreshItemDisplay(eventId);
        }
    } else if (action == "mark_all_read") {
        for (auto it = m_items.begin(); it != m_items.end(); ++it) {
            QJsonObject meta = it.value();
            meta.insert("read", true);
            it.value() = meta;
        }

        if (m_messageList != nullptr) {
            for (int index = 0; index < m_messageList->count(); ++index) {
                QListWidgetItem *item = m_messageList->item(index);

                if (item != nullptr) {
                    const QString eventId =
                        item->data(EventIdRole).toString();
                    refreshItemDisplay(eventId);
                }
            }
        }

        setStatusText("已全部标记为已读");
    } else if (action == "delete") {
        for (const QJsonValue &value : eventIds) {
            const QString eventId = value.toString().trimmed();

            if (eventId.isEmpty()) {
                continue;
            }

            m_items.remove(eventId);
            QListWidgetItem *item = findItemByEventId(eventId);

            if (item != nullptr && m_messageList != nullptr) {
                delete m_messageList->takeItem(
                    m_messageList->row(item)
                );
            }

            if (eventId == m_selectedEventId) {
                m_selectedEventId.clear();

                if (m_detailView != nullptr) {
                    m_detailView->clear();
                }
            }
        }

        if (m_messageList != nullptr) {
            m_messageList->viewport()->update();
        }

        setStatusText("已删除选中邮件");
    }
}


void MailboxDialog::applyError(const QJsonObject &event)
{
    const QString message = event.value("message").toString(
        QStringLiteral("钉钉信箱请求失败")
    );

    setStatusText("错误：" + message);

    if (event.value("need_dingtalk_login").toBool(false)) {
        m_items.clear();
        m_selectedEventId.clear();

        if (m_messageList != nullptr) {
            m_messageList->clear();
        }

        if (m_detailView != nullptr) {
            m_detailView->setHtml(
                QString(
                    "<p style=\"color:%1;\">%2</p>"
                ).arg(
                    themeColors(currentTheme()).textMuted,
                    escapeHtml(message)
                )
            );
        }
    }
}
