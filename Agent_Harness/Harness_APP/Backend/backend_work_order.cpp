#include "backend_work_order.h"

#include <QByteArray>
#include <QComboBox>
#include <QDateTime>
#include <QFile>
#include <QFileDialog>
#include <QFileInfo>
#include <QFormLayout>
#include <QGroupBox>
#include <QHBoxLayout>
#include <QJsonArray>
#include <QLabel>
#include <QLineEdit>
#include <QListWidget>
#include <QListWidgetItem>
#include <QMap>
#include <QPlainTextEdit>
#include <QPushButton>
#include <QTextBrowser>
#include <QUrl>
#include <QVBoxLayout>

#include <utility>


namespace {

QJsonObject makeRequest(const QString &type)
{
    QJsonObject object;
    object.insert("type", type);
    return object;
}

QString formatTime(double seconds)
{
    if (seconds <= 0) {
        return "";
    }
    return QDateTime::fromSecsSinceEpoch(qint64(seconds))
        .toString("yyyy-MM-dd HH:mm");
}

QString formatSize(qint64 bytes)
{
    if (bytes < 1024) {
        return QString("%1 B").arg(bytes);
    }
    if (bytes < 1024 * 1024) {
        return QString("%1 KB").arg(double(bytes) / 1024.0, 0, 'f', 1);
    }
    return QString("%1 MB").arg(double(bytes) / (1024.0 * 1024.0), 0, 'f', 2);
}

}


WorkOrderDialog::WorkOrderDialog(
    QWidget *parent,
    std::function<void(const QJsonObject &)> sender
)
    : QDialog(parent)
    , m_send(std::move(sender))
{
    setObjectName("workOrderDialog");
    setWindowTitle("工单");
    resize(1060, 780);

    auto *root = new QVBoxLayout(this);
    auto *topRow = new QHBoxLayout();
    auto *title = new QLabel("工单", this);
    title->setObjectName("workOrderTitle");
    auto *refreshButton = new QPushButton("刷新", this);
    refreshButton->setObjectName("workOrderRefreshButton");
    m_statusLabel = new QLabel(this);
    m_statusLabel->setObjectName("workOrderStatusLabel");
    topRow->addWidget(title);
    topRow->addSpacing(16);
    topRow->addWidget(m_statusLabel, 1);
    topRow->addWidget(refreshButton);
    root->addLayout(topRow);

    auto *columns = new QHBoxLayout();
    root->addLayout(columns, 1);

    auto *left = new QVBoxLayout();
    columns->addLayout(left, 1);
    left->addWidget(new QLabel("我的工单（创建或分配给我）", this));
    m_orderList = new QListWidget(this);
    m_orderList->setObjectName("workOrderList");
    left->addWidget(m_orderList, 1);

    auto *right = new QVBoxLayout();
    columns->addLayout(right, 2);

    auto *createBox = new QGroupBox("新建工单", this);
    auto *createForm = new QFormLayout(createBox);
    m_titleEdit = new QLineEdit(createBox);
    m_titleEdit->setObjectName("workOrderTitleEdit");
    m_descriptionEdit = new QPlainTextEdit(createBox);
    m_descriptionEdit->setObjectName("workOrderDescriptionEdit");
    m_descriptionEdit->setMaximumHeight(80);
    m_assigneeCombo = new QComboBox(createBox);
    m_assigneeCombo->setObjectName("workOrderAssigneeCombo");
    m_priorityCombo = new QComboBox(createBox);
    m_priorityCombo->addItems({"低", "一般", "高", "紧急"});
    m_priorityCombo->setCurrentText("一般");
    m_filesList = new QListWidget(createBox);
    m_filesList->setObjectName("workOrderFilesList");
    m_filesList->setMaximumHeight(72);
    auto *addFilesButton = new QPushButton("添加附件", createBox);
    addFilesButton->setObjectName("workOrderAddFilesButton");
    m_createButton = new QPushButton("创建并通知负责人", createBox);
    m_createButton->setObjectName("workOrderCreateButton");
    createForm->addRow("标题", m_titleEdit);
    createForm->addRow("说明", m_descriptionEdit);
    createForm->addRow("负责人", m_assigneeCombo);
    createForm->addRow("优先级", m_priorityCombo);
    createForm->addRow("附件", m_filesList);
    auto *fileButtons = new QHBoxLayout();
    fileButtons->addWidget(addFilesButton);
    fileButtons->addStretch(1);
    createForm->addRow("", fileButtons);
    createForm->addRow("", m_createButton);
    right->addWidget(createBox);

    auto *detailBox = new QGroupBox("工单详情", this);
    auto *detailLayout = new QVBoxLayout(detailBox);
    m_detailView = new QTextBrowser(detailBox);
    m_detailView->setObjectName("workOrderDetailView");
    m_detailView->setOpenLinks(false);
    detailLayout->addWidget(m_detailView, 1);
    auto *updateRow = new QHBoxLayout();
    m_statusCombo = new QComboBox(detailBox);
    m_statusCombo->addItems({"待处理", "处理中", "已完成", "已关闭"});
    m_noteEdit = new QLineEdit(detailBox);
    m_noteEdit->setPlaceholderText("处理说明（可选）");
    m_updateButton = new QPushButton("更新状态", detailBox);
    updateRow->addWidget(m_statusCombo);
    updateRow->addWidget(m_noteEdit, 1);
    updateRow->addWidget(m_updateButton);
    detailLayout->addLayout(updateRow);
    right->addWidget(detailBox, 1);

    auto *closeButton = new QPushButton("关闭", this);
    root->addWidget(closeButton, 0, Qt::AlignRight);

    connect(refreshButton, &QPushButton::clicked, this, [this]() { refreshAll(); });
    connect(closeButton, &QPushButton::clicked, this, &QDialog::hide);
    connect(addFilesButton, &QPushButton::clicked, this, [this]() { onAddFilesClicked(); });
    connect(m_createButton, &QPushButton::clicked, this, [this]() { onCreateClicked(); });
    connect(m_updateButton, &QPushButton::clicked, this, [this]() { onUpdateClicked(); });
    connect(
        m_detailView,
        &QTextBrowser::anchorClicked,
        this,
        [this](const QUrl &url) {
            const QString value = url.toString();
            if (!value.startsWith("attachment:")) {
                return;
            }
            const QString attachmentId = value.mid(QString("attachment:").size());
            QJsonObject request = makeRequest("work_order_download_attachment");
            request.insert("work_order_id", m_selectedOrderId);
            request.insert("attachment_id", attachmentId);
            m_send(request);
        }
    );
    connect(m_orderList, &QListWidget::itemSelectionChanged, this, [this]() {
        QListWidgetItem *item = m_orderList->currentItem();
        if (item == nullptr) {
            return;
        }
        const QString orderId = item->data(Qt::UserRole).toString();
        if (!orderId.isEmpty()) {
            requestDetail(orderId);
        }
    });

    refreshAll();
}


void WorkOrderDialog::setStatusText(const QString &text)
{
    if (m_statusLabel) {
        m_statusLabel->setText(text);
    }
}


void WorkOrderDialog::refreshAll()
{
    QJsonObject accounts = makeRequest("work_order_accounts");
    m_send(accounts);
    QJsonObject list = makeRequest("work_order_list");
    list.insert("limit", 50);
    m_send(list);
    setStatusText("正在加载工单…");
}


void WorkOrderDialog::handleServerEvent(const QJsonObject &event)
{
    const QString type = event.value("type").toString();
    if (type == "work_order_accounts_result") {
        handleAccounts(event);
    } else if (type == "work_order_list_result") {
        handleOrders(event);
    } else if (type == "work_order_detail_result") {
        handleDetail(event);
    } else if (type == "work_order_created") {
        handleCreated(event);
    } else if (type == "work_order_updated") {
        handleUpdated(event);
    } else if (type == "work_order_attachment_result") {
        handleAttachment(event);
    } else if (type == "work_order_error") {
        handleError(event);
    }
}


void WorkOrderDialog::handleAccounts(const QJsonObject &event)
{
    if (!event.value("success").toBool()) {
        return;
    }
    const qint32 selected = m_assigneeCombo->currentData().toInt();
    m_assigneeCombo->clear();
    for (const QJsonValue &value : event.value("accounts").toArray()) {
        const QJsonObject account = value.toObject();
        const int id = account.value("accountId").toInt();
        const QString username = account.value("username").toString();
        const QString dingtalk = account.value("dingtalkUserId").toString();
        QString label = QString("%1（ID %2）").arg(username).arg(id);
        if (dingtalk.isEmpty()) {
            label += " 未绑定钉钉";
        } else {
            label += " 钉钉：" + dingtalk;
        }
        m_assigneeCombo->addItem(label, id);
        if (id == selected) {
            m_assigneeCombo->setCurrentIndex(m_assigneeCombo->count() - 1);
        }
    }
}


void WorkOrderDialog::handleOrders(const QJsonObject &event)
{
    if (!event.value("success").toBool()) {
        return;
    }
    m_orderList->blockSignals(true);
    m_orderList->clear();
    for (const QJsonValue &value : event.value("orders").toArray()) {
        const QJsonObject order = value.toObject();
        const QString title = order.value("title").toString();
        const QString status = order.value("status").toString();
        const QString assignee = order.value("assigneeName").toString();
        auto *item = new QListWidgetItem(
            QString("[%1] %2 — %3").arg(status, title, assignee)
        );
        item->setData(Qt::UserRole, order.value("id").toString());
        m_orderList->addItem(item);
        if (order.value("id").toString() == m_selectedOrderId) {
            m_orderList->setCurrentItem(item);
        }
    }
    m_orderList->blockSignals(false);
    setStatusText(QString("共 %1 条工单").arg(m_orderList->count()));
}


void WorkOrderDialog::requestDetail(const QString &workOrderId)
{
    m_selectedOrderId = workOrderId;
    QJsonObject request = makeRequest("work_order_get");
    request.insert("work_order_id", workOrderId);
    m_send(request);
}


void WorkOrderDialog::handleDetail(const QJsonObject &event)
{
    if (!event.value("success").toBool()) {
        return;
    }
    const QJsonObject order = event.value("workOrder").toObject();
    m_selectedOrderId = order.value("id").toString();
    m_attachmentNames.clear();
    QString html = "<h3>" + order.value("title").toString().toHtmlEscaped() + "</h3>";
    html += "<p>状态：" + order.value("status").toString().toHtmlEscaped()
        + "　优先级：" + order.value("priority").toString().toHtmlEscaped() + "</p>";
    html += "<p>工单号：" + m_selectedOrderId.toHtmlEscaped()
        + "<br>创建人：" + order.value("creatorName").toString().toHtmlEscaped()
        + "<br>负责人：" + order.value("assigneeName").toString().toHtmlEscaped() + "</p>";
    html += "<p>说明：<br>" + order.value("description").toString().toHtmlEscaped() + "</p>";
    const QJsonArray attachments = order.value("attachments").toArray();
    if (!attachments.isEmpty()) {
        html += "<p>附件：</p><ul>";
        for (const QJsonValue &value : attachments) {
            const QJsonObject attachment = value.toObject();
            const QString id = attachment.value("attachmentId").toString();
            const QString name = attachment.value("name").toString();
            m_attachmentNames.insert(id, name);
            html += QString("<li><a href=\"attachment:%1\">%2</a> (%3)</li>")
                .arg(id.toHtmlEscaped(), name.toHtmlEscaped(),
                     formatSize(qint64(attachment.value("size").toDouble())));
        }
        html += "</ul>";
    }
    html += "<p>处理记录：</p><ul>";
    for (const QJsonValue &value : order.value("events").toArray()) {
        const QJsonObject item = value.toObject();
        QString line = QString("%1 %2 %3 → %4")
            .arg(formatTime(item.value("createdAt").toDouble()),
                 item.value("actorName").toString(),
                 item.value("oldStatus").toString(),
                 item.value("newStatus").toString())
            .toHtmlEscaped();
        const QString note = item.value("note").toString().trimmed();
        if (!note.isEmpty()) {
            line += "：" + note.toHtmlEscaped();
        }
        html += "<li>" + line + "</li>";
    }
    html += "</ul>";
    m_detailView->setHtml(html);
    m_statusCombo->setCurrentText(order.value("status").toString());
}


void WorkOrderDialog::onCreateClicked()
{
    const QString titleText = m_titleEdit->text().trimmed();
    if (titleText.isEmpty()) {
        setStatusText("请填写工单标题");
        return;
    }
    const int assignee = m_assigneeCombo->currentData().toInt();
    if (assignee <= 0) {
        setStatusText("请选择负责人");
        return;
    }
    QJsonObject request = makeRequest("work_order_create");
    request.insert("title", titleText);
    request.insert("description", m_descriptionEdit->toPlainText());
    request.insert("assignee_account_id", assignee);
    request.insert("priority", m_priorityCombo->currentText());
    QJsonArray files;
    for (const auto &pending : m_pendingFiles) {
        QJsonObject file;
        file.insert("name", pending.first);
        file.insert("dataBase64", QString::fromLatin1(pending.second.toBase64()));
        files.append(file);
    }
    request.insert("attachments", files);
    m_send(request);
    setStatusText("正在创建工单…");
}


void WorkOrderDialog::onUpdateClicked()
{
    if (m_selectedOrderId.isEmpty()) {
        setStatusText("请先选择工单");
        return;
    }
    QJsonObject request = makeRequest("work_order_update_status");
    request.insert("work_order_id", m_selectedOrderId);
    request.insert("status", m_statusCombo->currentText());
    request.insert("note", m_noteEdit->text().trimmed());
    m_send(request);
    setStatusText("正在更新工单状态…");
}


void WorkOrderDialog::onAddFilesClicked()
{
    const QStringList files = QFileDialog::getOpenFileNames(this, "选择工单附件");
    for (const QString &path : files) {
        QFile file(path);
        if (!file.open(QIODevice::ReadOnly)) {
            setStatusText("无法读取附件：" + QFileInfo(path).fileName());
            continue;
        }
        QByteArray data = file.readAll();
        if (data.size() > 20 * 1024 * 1024) {
            setStatusText("附件过大（单文件上限 20MB）：" + QFileInfo(path).fileName());
            continue;
        }
        m_pendingFiles.append({QFileInfo(path).fileName(), data});
        m_filesList->addItem(
            QFileInfo(path).fileName() + " (" + formatSize(data.size()) + ")"
        );
    }
}


void WorkOrderDialog::handleCreated(const QJsonObject &event)
{
    if (!event.value("success").toBool()) {
        handleError(event);
        return;
    }
    const QJsonObject order = event.value("workOrder").toObject();
    const QJsonObject notification = event.value("notification").toObject();
    const bool noticeOk = notification.value("success").toBool();
    setStatusText(
        QString("工单 %1 已创建；钉钉通知：%2")
            .arg(order.value("id").toString(), noticeOk ? "成功" : "未发送")
    );
    m_titleEdit->clear();
    m_descriptionEdit->clear();
    m_filesList->clear();
    m_pendingFiles.clear();
    m_selectedOrderId = order.value("id").toString();
    refreshAll();
    requestDetail(m_selectedOrderId);
}


void WorkOrderDialog::handleUpdated(const QJsonObject &event)
{
    if (!event.value("success").toBool()) {
        handleError(event);
        return;
    }
    const QJsonObject order = event.value("workOrder").toObject();
    m_selectedOrderId = order.value("id").toString();
    setStatusText("工单状态已更新");
    m_noteEdit->clear();
    handleDetail(event);
    refreshAll();
}


void WorkOrderDialog::handleAttachment(const QJsonObject &event)
{
    if (!event.value("success").toBool()) {
        handleError(event);
        return;
    }
    const QString name = event.value("name").toString();
    const QString path = QFileDialog::getSaveFileName(this, "保存工单附件", name);
    if (path.isEmpty()) {
        return;
    }
    const QByteArray data = QByteArray::fromBase64(
        event.value("dataBase64").toString().toLatin1()
    );
    QFile file(path);
    if (!file.open(QIODevice::WriteOnly) || file.write(data) != data.size()) {
        setStatusText("保存附件失败");
        return;
    }
    setStatusText("附件已保存：" + path);
}


void WorkOrderDialog::handleError(const QJsonObject &event)
{
    setStatusText("操作失败：" + event.value("message").toString());
}
