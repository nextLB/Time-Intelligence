#include "backend_mailbox.h"

#include "backend_transport.h"

#include <QFont>
#include <QHBoxLayout>
#include <QJsonArray>
#include <QJsonDocument>
#include <QJsonValue>
#include <QLabel>
#include <QListWidget>
#include <QListWidgetItem>
#include <QPushButton>
#include <QTextBrowser>
#include <QVBoxLayout>

#include <utility>


namespace {

QString escapeHtml(const QString &text)
{
    return text.toHtmlEscaped();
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
    resize(1040, 720);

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

    auto *columns = new QHBoxLayout();
    root->addLayout(columns, 1);

    auto *left = new QVBoxLayout();
    columns->addLayout(left, 1);
    left->addWidget(new QLabel("审批提醒邮件", this));

    m_messageList = new QListWidget(this);
    m_messageList->setObjectName("mailboxList");
    m_messageList->setWordWrap(true);
    left->addWidget(m_messageList, 1);

    auto *right = new QVBoxLayout();
    columns->addLayout(right, 2);
    right->addWidget(new QLabel("邮件详情", this));

    m_detailView = new QTextBrowser(this);
    m_detailView->setObjectName("mailboxDetailView");
    m_detailView->setOpenLinks(false);
    right->addWidget(m_detailView, 1);

    auto *closeButton = new QPushButton("关闭", this);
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
                item->data(Qt::UserRole).toString();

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


QString MailboxDialog::itemDisplayText(const QJsonObject &item)
{
    const QString title =
        item.value("title").toString().trimmed().isEmpty()
            ? QStringLiteral("钉钉审批待办")
            : item.value("title").toString().trimmed();
    const QString label = item.value("changeLabel").toString().trimmed();
    const QString time = item.value("receivedAtText").toString().trimmed();
    const bool read = item.value("read").toBool(false);

    QString secondLine = label;

    if (!time.isEmpty()) {
        secondLine += secondLine.isEmpty()
            ? time
            : QString(" · ") + time;
    }

    const QString prefix = read ? QString("    ") : QString("● ");

    if (secondLine.isEmpty()) {
        return prefix + title;
    }

    return prefix + title + "\n    " + secondLine;
}


void MailboxDialog::refreshItemDisplay(const QString &eventId)
{
    QListWidgetItem *item = findItemByEventId(eventId);

    if (item == nullptr) {
        return;
    }

    const QJsonObject meta = m_items.value(eventId);
    const bool read = meta.value("read").toBool(false);

    item->setText(itemDisplayText(meta));

    QFont font = item->font();
    font.setBold(!read);
    item->setFont(font);
    item->setData(Qt::UserRole, eventId);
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
            && item->data(Qt::UserRole).toString() == eventId) {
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

        auto *listItem = new QListWidgetItem(itemDisplayText(item));
        listItem->setData(Qt::UserRole, eventId);

        QFont font = listItem->font();
        font.setBold(!item.value("read").toBool(false));
        listItem->setFont(font);
        listItem->setToolTip(item.value("title").toString());

        if (m_messageList != nullptr) {
            m_messageList->addItem(listItem);
        }
    }

    const int unread = event.value("unreadCount").toInt(0);
    const int total = event.value("total").toInt(items.size());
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
    QString html;
    const QString title =
        detail.value("title").toString().trimmed().isEmpty()
            ? nonEmptyText(item.value("title"), "钉钉审批待办")
            : detail.value("title").toString().trimmed();

    html += QString("<h3>%1</h3>").arg(escapeHtml(title));

    auto addLine = [&html](const QString &label, const QString &value) {
        if (!value.trimmed().isEmpty()) {
            html += QString("<p><b>%1：</b>%2</p>")
                .arg(escapeHtml(label), escapeHtml(value));
        }
    };

    addLine("事件", nonEmptyText(item.value("changeLabel")));
    addLine("接收时间", nonEmptyText(item.value("receivedAtText")));
    addLine("监控账号", nonEmptyText(item.value("staffId")));
    addLine("实例 ID", nonEmptyText(item.value("processInstanceId")));
    addLine("任务 ID", nonEmptyText(item.value("taskId")));

    if (!detail.isEmpty()) {
        html += "<hr/>";

        addLine("审批状态", nonEmptyText(detail.value("statusLabel")));
        addLine("审批结果", nonEmptyText(detail.value("resultLabel")));
        addLine("发起人", nonEmptyText(detail.value("originatorUserId")));
        addLine("发起部门", nonEmptyText(detail.value("originatorDeptName")));
        addLine("创建时间", nonEmptyText(detail.value("createTime")));
        addLine("完成时间", nonEmptyText(detail.value("finishTime")));

        const QJsonArray formValues =
            detail.value("formComponentValues").toArray();

        if (!formValues.isEmpty()) {
            html += "<h4>表单字段</h4>";
            html += "<table border=\"1\" cellspacing=\"0\" cellpadding=\"4\">";
            html += "<tr><th>字段</th><th>值</th></tr>";

            for (const QJsonValue &value : formValues) {
                if (!value.isObject()) {
                    continue;
                }

                const QJsonObject field = value.toObject();
                const QString name = nonEmptyText(field.value("name"));
                const QString fieldValue =
                    nonEmptyText(field.value("value"));

                html += QString(
                    "<tr><td>%1</td><td>%2</td></tr>"
                ).arg(escapeHtml(name), escapeHtml(fieldValue));
            }

            html += "</table>";
        }

        const QJsonArray tasks = detail.value("tasks").toArray();

        if (!tasks.isEmpty()) {
            html += "<h4>审批任务</h4>";
            html += "<table border=\"1\" cellspacing=\"0\" cellpadding=\"4\">";
            html += "<tr><th>任务 ID</th><th>状态</th><th>结果</th><th>创建时间</th></tr>";

            for (const QJsonValue &value : tasks) {
                if (!value.isObject()) {
                    continue;
                }

                const QJsonObject task = value.toObject();

                html += QString(
                    "<tr><td>%1</td><td>%2</td><td>%3</td><td>%4</td></tr>"
                ).arg(
                    escapeHtml(nonEmptyText(task.value("taskId"))),
                    escapeHtml(nonEmptyText(task.value("statusLabel"))),
                    escapeHtml(nonEmptyText(task.value("resultLabel"))),
                    escapeHtml(nonEmptyText(task.value("createTime")))
                );
            }

            html += "</table>";
        }
    } else if (!detailError.trimmed().isEmpty()) {
        html += "<hr/>";
        html += QString("<p><b>详情获取失败：</b>%1</p>")
            .arg(escapeHtml(detailError));
    } else if (detailPending) {
        html += "<hr/>";
        html += "<p>表单详情暂未获取，请稍后重新打开该邮件。</p>";
    } else {
        html += "<hr/>";
        html += "<p>暂无表单详情。</p>";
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
                        item->data(Qt::UserRole).toString();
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
                QString("<p>%1</p>").arg(escapeHtml(message))
            );
        }
    }
}
