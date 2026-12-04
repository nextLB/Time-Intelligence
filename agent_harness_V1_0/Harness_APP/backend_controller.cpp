
#include "backend_controller.h"

#include "jsonl_parser.h"

#include <QAbstractScrollArea>
#include <QAbstractSocket>
#include <QAction>
#include <QApplication>
#include <QBuffer>
#include <QClipboard>
#include <QDialog>
#include <QDragEnterEvent>
#include <QDragMoveEvent>
#include <QDropEvent>
#include <QEvent>
#include <QFileDialog>
#include <QFileInfo>
#include <QHBoxLayout>
#include <QImage>
#include <QInputMethodEvent>
#include <QJsonArray>
#include <QJsonDocument>
#include <QJsonParseError>
#include <QJsonObject>
#include <QKeyEvent>
#include <QKeySequence>
#include <QLabel>
#include <QLayout>
#include <QLineEdit>
#include <QListWidget>
#include <QListWidgetItem>
#include <QMenu>
#include <QMessageBox>
#include <QMimeData>
#include <QPlainTextEdit>
#include <QPushButton>
#include <QTcpSocket>
#include <QUrl>
#include <QVBoxLayout>
#include <QWidget>

#include <cstdio>


namespace {
constexpr int kMaxImages = 4;
constexpr qint64 kMaxImageBytes = 5LL * 1024 * 1024;
constexpr int kMaxImageEdge = 1568;
}


// ============================================================
// 构造与界面绑定
// ============================================================

BackendController::BackendController(
    const QString &host,
    quint16 port,
    QObject *parent
)
    : QObject(parent),
      m_socket(new QTcpSocket(this)),
      m_host(host),
      m_port(port),
      m_localTools(this)
{
    QObject::connect(
        m_socket,
        &QTcpSocket::connected,
        this,
        [this]() { onSocketConnected(); }
    );

    QObject::connect(
        m_socket,
        &QTcpSocket::readyRead,
        this,
        [this]() { onReadyRead(); }
    );

    QObject::connect(
        m_socket,
        &QTcpSocket::disconnected,
        this,
        [this]() { onSocketDisconnected(); }
    );

    QObject::connect(
        m_socket,
        &QTcpSocket::errorOccurred,
        this,
        [this]() { onSocketError(); }
    );

    QObject::connect(
        &m_localTools,
        &LocalToolExecutor::output,
        this,
        [this](const QString &callId, const QString &chunk, bool isStderr) {
            appendToolCallOutput(m_ui, m_state, callId, chunk, isStderr);
        }
    );

    QObject::connect(
        &m_localTools,
        &LocalToolExecutor::finished,
        this,
        [this](const QString &callId, const QJsonObject &result) {
            onLocalToolFinished(callId, result);
        }
    );
}


void BackendController::bindUi(const BackendUiRefs &refs)
{
    m_ui = refs;

    QObject::connect(
        refs.connectButton,
        &QPushButton::clicked,
        this,
        [this]() { onConnectClicked(); }
    );

    QObject::connect(
        refs.disconnectButton,
        &QPushButton::clicked,
        this,
        [this]() { onDisconnectClicked(); }
    );

    QObject::connect(
        refs.sendButton,
        &QPushButton::clicked,
        this,
        [this]() { onSendClicked(); }
    );

    QObject::connect(
        refs.loginButton,
        &QPushButton::clicked,
        this,
        [this]() { onLoginClicked(); }
    );

    QObject::connect(
        refs.registerButton,
        &QPushButton::clicked,
        this,
        [this]() { onRegisterClicked(); }
    );

    QObject::connect(
        refs.sendCodeButton,
        &QPushButton::clicked,
        this,
        [this]() { onSendCodeClicked(); }
    );

    QObject::connect(
        refs.profileButton,
        &QPushButton::clicked,
        this,
        [this]() { onProfileClicked(); }
    );

    QObject::connect(
        refs.logoutButton,
        &QPushButton::clicked,
        this,
        [this]() { onLogoutClicked(); }
    );

    QObject::connect(
        refs.profileSaveButton,
        &QPushButton::clicked,
        this,
        [this]() { onSaveProfileClicked(); }
    );

    QObject::connect(
        refs.profileChangePasswordButton,
        &QPushButton::clicked,
        this,
        [this]() { onChangePasswordClicked(); }
    );

    QObject::connect(
        refs.profileCloseButton,
        &QPushButton::clicked,
        this,
        [this]() { onCloseProfileClicked(); }
    );

    QObject::connect(
        refs.newConversationButton,
        &QPushButton::clicked,
        this,
        [this]() { onNewConversationClicked(); }
    );

    QObject::connect(
        refs.refreshHistoryButton,
        &QPushButton::clicked,
        this,
        [this]() { onRefreshHistoryClicked(); }
    );

    QObject::connect(
        refs.saveConversationButton,
        &QPushButton::clicked,
        this,
        [this]() { onSaveConversationClicked(); }
    );

    QObject::connect(
        refs.conversationList,
        &QListWidget::itemClicked,
        this,
        [this](QListWidgetItem *item) {
            onConversationSelected(item);
        }
    );

    if (refs.attachButton) {
        auto *menu = new QMenu(refs.attachButton);
        auto *pickAction = menu->addAction("传图");

        QObject::connect(
            pickAction,
            &QAction::triggered,
            this,
            [this]() { onPickImages(); }
        );

        refs.attachButton->setMenu(menu);
    }

    // 输入框与对话区都允许拖入图片。
    // QPlainTextEdit/QTextEdit 的拖放事件实际由 viewport 接收，
    // 所以必须同时给 viewport 设置接收并安装事件过滤器。
    const auto enableImageDrop = [this](QWidget *widget) {
        if (!widget) {
            return;
        }

        widget->setAcceptDrops(true);
        widget->installEventFilter(this);

        if (auto *scroll = qobject_cast<QAbstractScrollArea *>(widget)) {
            scroll->viewport()->setAcceptDrops(true);
            scroll->viewport()->installEventFilter(this);
        }
    };

    // 输入框上的 Enter/Ctrl+Enter 与粘贴也由这里统一处理
    enableImageDrop(refs.messageInput);
    enableImageDrop(refs.chatView);
}


bool BackendController::eventFilter(
    QObject *watched,
    QEvent *event
)
{
    const bool isMessageInput =
        watched == m_ui.messageInput;

    const bool isMessageViewport = (
        m_ui.messageInput
        && watched == m_ui.messageInput->viewport()
    );

    const bool isChatView = (
        m_ui.chatView && watched == m_ui.chatView
    );

    const bool isChatViewport = (
        m_ui.chatView
        && watched == m_ui.chatView->viewport()
    );

    if (
        !isMessageInput
        && !isMessageViewport
        && !isChatView
        && !isChatViewport
    ) {
        return QObject::eventFilter(watched, event);
    }

    // 记录输入法预编辑状态，避免中文选词时回车误发送
    if (event->type() == QEvent::InputMethod) {
        if (!isMessageInput) {
            return QObject::eventFilter(watched, event);
        }

        auto *inputMethodEvent =
            static_cast<QInputMethodEvent *>(event);

        m_imeComposing =
            !inputMethodEvent->preeditString().isEmpty();

        return QObject::eventFilter(watched, event);
    }

    // 拖拽进入：只接受图片或本地文件
    if (event->type() == QEvent::DragEnter) {
        auto *dragEvent = static_cast<QDragEnterEvent *>(event);
        const QMimeData *mime = dragEvent->mimeData();

        if (mime && (mime->hasImage() || mime->hasUrls())) {
            dragEvent->acceptProposedAction();
            return true;
        }

        return QObject::eventFilter(watched, event);
    }

    if (event->type() == QEvent::DragMove) {
        auto *dragEvent = static_cast<QDragMoveEvent *>(event);
        const QMimeData *mime = dragEvent->mimeData();

        if (mime && (mime->hasImage() || mime->hasUrls())) {
            dragEvent->acceptProposedAction();
            return true;
        }

        return QObject::eventFilter(watched, event);
    }

    // 拖拽释放：收集图片
    if (event->type() == QEvent::Drop) {
        auto *dropEvent = static_cast<QDropEvent *>(event);
        const QMimeData *mime = dropEvent->mimeData();

        if (mime && (mime->hasImage() || mime->hasUrls())) {
            addImageFromMime(mime);
            dropEvent->acceptProposedAction();
            return true;
        }

        return QObject::eventFilter(watched, event);
    }

    if (
        event->type() != QEvent::KeyPress
        || !isMessageInput
    ) {
        return QObject::eventFilter(watched, event);
    }

    auto *keyEvent = static_cast<QKeyEvent *>(event);

    // 粘贴：剪贴板是图片或文件时先收集为附件
    if (keyEvent->matches(QKeySequence::Paste)) {
        const QMimeData *mime = QApplication::clipboard()->mimeData();

        if (mime && (mime->hasImage() || mime->hasUrls())) {
            addImageFromMime(mime);
            return true;
        }

        return QObject::eventFilter(watched, event);
    }

    const bool isEnter =
        keyEvent->key() == Qt::Key_Return ||
        keyEvent->key() == Qt::Key_Enter;

    if (!isEnter || m_imeComposing) {
        return QObject::eventFilter(watched, event);
    }

    // Ctrl+Enter：插入换行
    if (keyEvent->modifiers() & Qt::ControlModifier) {
        m_ui.messageInput->insertPlainText("\n");
        return true;
    }

    // 单独 Enter：发送消息
    onSendClicked();
    return true;
}


void BackendController::onPickImages()
{
    const QStringList files = QFileDialog::getOpenFileNames(
        m_ui.messageInput,
        "选择图片",
        QString(),
        "图片 (*.png *.jpg *.jpeg *.webp *.bmp *.gif);;"
        "所有文件 (*.*)"
    );

    for (const QString &path : files) {
        addImageFile(path);
    }
}


void BackendController::addImageFromMime(const QMimeData *mime)
{
    if (!mime) {
        return;
    }

    if (mime->hasImage()) {
        const QImage image = qvariant_cast<QImage>(
            mime->imageData()
        );

        if (!image.isNull()) {
            addImageData(image, "clipboard.png");
        }
    }

    if (mime->hasUrls()) {
        for (const QUrl &url : mime->urls()) {
            if (url.isLocalFile()) {
                addImageFile(url.toLocalFile());
            }
        }
    }
}


void BackendController::addImageFile(const QString &path)
{
    if (m_pendingImages.size() >= kMaxImages) {
        appendChatNotice(
            m_ui,
            m_state,
            QString("最多添加 %1 张图片").arg(kMaxImages),
            "#FF6B7A"
        );
        return;
    }

    const QImage image(path);

    if (image.isNull()) {
        appendChatNotice(
            m_ui,
            m_state,
            "无法读取该图片：" + QFileInfo(path).fileName(),
            "#FF6B7A"
        );
        return;
    }

    addImageData(image, QFileInfo(path).fileName());
}


void BackendController::addImageData(
    const QImage &source,
    const QString &name
)
{
    if (source.isNull()) {
        return;
    }

    if (m_pendingImages.size() >= kMaxImages) {
        appendChatNotice(
            m_ui,
            m_state,
            QString("最多添加 %1 张图片").arg(kMaxImages),
            "#FF6B7A"
        );
        return;
    }

    QImage image = source;

    if (image.width() > kMaxImageEdge ||
        image.height() > kMaxImageEdge) {
        image = image.scaled(
            kMaxImageEdge,
            kMaxImageEdge,
            Qt::KeepAspectRatio,
            Qt::SmoothTransformation
        );
    }

    QByteArray bytes;
    QBuffer buffer(&bytes);

    buffer.open(QIODevice::WriteOnly);

    QString mime;
    QString extension;

    if (image.hasAlphaChannel()) {
        image.save(&buffer, "PNG");
        mime = "image/png";
        extension = ".png";
    } else {
        image.save(&buffer, "JPEG", 85);
        mime = "image/jpeg";
        extension = ".jpg";
    }

    buffer.close();

    if (bytes.isEmpty()) {
        appendChatNotice(
            m_ui,
            m_state,
            "图片编码失败：" + name,
            "#FF6B7A"
        );
        return;
    }

    if (bytes.size() > kMaxImageBytes) {
        appendChatNotice(
            m_ui,
            m_state,
            "图片过大，请选择更小的图片",
            "#FF6B7A"
        );
        return;
    }

    PendingImage item;

    item.name = QFileInfo(name).completeBaseName() + extension;
    item.mime = mime;
    item.byteSize = static_cast<int>(bytes.size());
    item.dataBase64 = bytes.toBase64();
    item.thumbnail = QPixmap::fromImage(
        image.scaled(
            64,
            64,
            Qt::KeepAspectRatio,
            Qt::SmoothTransformation
        )
    );

    m_pendingImages.append(item);
    renderAttachments();
}


void BackendController::renderAttachments()
{
    if (!m_ui.attachmentBar) {
        return;
    }

    auto *layout = qobject_cast<QHBoxLayout *>(
        m_ui.attachmentBar->layout()
    );

    if (!layout) {
        return;
    }

    while (QLayoutItem *child = layout->takeAt(0)) {
        if (QWidget *widget = child->widget()) {
            widget->deleteLater();
        }

        delete child;
    }

    if (m_pendingImages.isEmpty()) {
        m_ui.attachmentBar->hide();
        return;
    }

    for (int i = 0; i < m_pendingImages.size(); ++i) {
        const PendingImage &image = m_pendingImages.at(i);

        auto *thumbWrap = new QWidget(m_ui.attachmentBar);

        thumbWrap->setObjectName("attachmentThumb");

        auto *thumbLayout = new QVBoxLayout(thumbWrap);

        thumbLayout->setContentsMargins(4, 4, 4, 4);
        thumbLayout->setSpacing(2);

        auto *thumb = new QLabel(thumbWrap);

        thumb->setPixmap(image.thumbnail);
        thumb->setFixedSize(64, 64);
        thumb->setAlignment(Qt::AlignCenter);

        auto *remove = new QPushButton("×", thumbWrap);

        remove->setObjectName("attachmentRemove");
        remove->setFixedHeight(18);
        remove->setCursor(Qt::PointingHandCursor);

        QObject::connect(
            remove,
            &QPushButton::clicked,
            this,
            [this, i]() {
                if (i >= 0 && i < m_pendingImages.size()) {
                    m_pendingImages.removeAt(i);
                    renderAttachments();
                }
            }
        );

        thumbLayout->addWidget(thumb);
        thumbLayout->addWidget(remove);
        layout->addWidget(thumbWrap);
    }

    layout->addStretch(1);
    m_ui.attachmentBar->show();
}


void BackendController::clearAttachments()
{
    m_pendingImages.clear();
    renderAttachments();
}


void BackendController::disconnectFromHost()
{
    if (m_socket->state() != QAbstractSocket::UnconnectedState) {
        m_socket->disconnectFromHost();
    }
}


// ============================================================
// 用户操作
// ============================================================

void BackendController::onConnectClicked()
{
    const QString skKey =
        m_ui.skKeyInput->text().trimmed();

    if (skKey.isEmpty()) {
        m_ui.skKeyInput->setFocus();
        return;
    }

    if (!m_state.loggedIn) {
        setAuthStatus(m_ui, "请先登录账号");
        showAuthPage(m_ui);
        return;
    }

    if (m_socket->state() != QAbstractSocket::ConnectedState) {
        setBackendUiUnauthenticated(m_ui, m_state);
        setAuthStatus(
            m_ui,
            "与服务器的连接已断开，请重新登录"
        );
        return;
    }

    if (m_state.connected) {
        return;
    }

    // 重置模型连接状态，但保留账号登录态
    setBackendUiDisconnected(m_ui, m_state);
    m_ui.chatView->clear();
    m_ui.currentConversationLabel->setText("当前：连接中");

    m_state.skKey = skKey;
    m_socketFailureNotified = false;

    m_ui.connectButton->setEnabled(false);
    m_ui.disconnectButton->setEnabled(false);
    m_ui.sendButton->setEnabled(false);
    m_ui.userIdLabel->setText("连接中");

    QJsonObject request;

    request.insert("type", "connect");
    request.insert("sk-key", skKey);

    sendRequest(request);

    fprintf(stdout, "[Harness] Connecting model session...\n");

    fflush(stdout);
}


// ============================================================
// 登录 / 注册操作
// ============================================================

void BackendController::onLoginClicked()
{
    if (m_state.loggedIn || m_state.authBusy) {
        return;
    }

    const QString account =
        m_ui.loginAccountInput->text().trimmed();
    const QString password =
        m_ui.loginPasswordInput->text();

    if (account.isEmpty() || password.isEmpty()) {
        setAuthStatus(m_ui, "请输入邮箱/用户名和密码");
        return;
    }

    QJsonObject request;

    request.insert("type", "login");
    request.insert("account", account);
    request.insert("password", password);

    sendAuthRequest(request);
}


void BackendController::onRegisterClicked()
{
    if (m_state.loggedIn || m_state.authBusy) {
        return;
    }

    const QString email =
        m_ui.registerEmailInput->text().trimmed();
    const QString code =
        m_ui.registerCodeInput->text().trimmed();
    const QString username =
        m_ui.registerUsernameInput->text().trimmed();
    const QString password =
        m_ui.registerPasswordInput->text();

    if (email.isEmpty() || code.isEmpty() ||
        username.isEmpty() || password.isEmpty()) {

        setAuthStatus(
            m_ui,
            "请填写邮箱、验证码、用户名和密码"
        );
        return;
    }

    QJsonObject request;

    request.insert("type", "register");
    request.insert("email", email);
    request.insert("code", code);
    request.insert("username", username);
    request.insert("password", password);

    sendAuthRequest(request);
}


void BackendController::onSendCodeClicked()
{
    if (m_state.loggedIn || m_state.authBusy) {
        return;
    }

    const QString email =
        m_ui.registerEmailInput->text().trimmed();

    if (email.isEmpty()) {
        setAuthStatus(m_ui, "请先填写邮箱");
        m_ui.registerEmailInput->setFocus();
        return;
    }

    QJsonObject request;

    request.insert("type", "send_code");
    request.insert("email", email);

    sendAuthRequest(request);
}


void BackendController::sendAuthRequest(
    const QJsonObject &request
)
{
    m_state.authBusy = true;
    setAuthControlsEnabled(m_ui, m_state);

    if (m_socket->state() == QAbstractSocket::ConnectedState) {
        setAuthStatus(m_ui, "正在处理...");
        sendRequest(request);
        return;
    }

    m_pendingAuthRequest = request;
    m_socketFailureNotified = false;

    setAuthStatus(m_ui, "正在连接后端...");

    if (m_socket->state() == QAbstractSocket::UnconnectedState) {
        m_socket->connectToHost(m_host, m_port);
    }
}


// ============================================================
// 个人信息 / 切换账号
// ============================================================

void BackendController::onProfileClicked()
{
    if (!m_state.loggedIn ||
        m_state.assistantActive ||
        m_state.accountBusy) {

        return;
    }

    if (m_socket->state() != QAbstractSocket::ConnectedState) {
        setBackendUiUnauthenticated(m_ui, m_state);
        setAuthStatus(
            m_ui,
            "与服务器的连接已断开，请重新登录"
        );
        return;
    }

    openProfileDialog(m_ui, m_state);
}


void BackendController::onLogoutClicked()
{
    if (!m_state.loggedIn ||
        m_state.assistantActive ||
        m_state.accountBusy) {

        return;
    }

    if (m_socket->state() != QAbstractSocket::ConnectedState) {
        setBackendUiUnauthenticated(m_ui, m_state);
        setAuthStatus(
            m_ui,
            "与服务器的连接已断开，请重新登录"
        );
        return;
    }

    const auto answer = QMessageBox::question(
        nullptr,
        "切换账号",
        "确定退出当前账号吗？"
    );

    if (answer != QMessageBox::Yes) {
        return;
    }

    if (m_ui.profileDialog) {
        m_ui.profileDialog->hide();
    }

    clearAttachments();

    m_state.accountBusy = true;
    setAccountControlsEnabled(m_ui, m_state);

    QJsonObject request;

    request.insert("type", "logout");

    sendRequest(request);
}


void BackendController::onSaveProfileClicked()
{
    if (!m_state.loggedIn || m_state.accountBusy) {
        return;
    }

    const QString username =
        m_ui.profileUsernameInput->text().trimmed();

    if (username.isEmpty()) {
        if (m_ui.profileStatusLabel) {
            m_ui.profileStatusLabel->setText("用户名不能为空");
        }
        return;
    }

    m_state.accountBusy = true;
    setAccountControlsEnabled(m_ui, m_state);

    if (m_ui.profileStatusLabel) {
        m_ui.profileStatusLabel->setText("正在保存...");
    }

    QJsonObject request;

    request.insert("type", "update_profile");
    request.insert("username", username);

    sendRequest(request);
}


void BackendController::onChangePasswordClicked()
{
    if (!m_state.loggedIn || m_state.accountBusy) {
        return;
    }

    const QString oldPassword =
        m_ui.profileOldPasswordInput->text();
    const QString newPassword =
        m_ui.profileNewPasswordInput->text();

    if (oldPassword.isEmpty() || newPassword.isEmpty()) {
        if (m_ui.profileStatusLabel) {
            m_ui.profileStatusLabel->setText(
                "请填写原密码和新密码"
            );
        }
        return;
    }

    m_state.accountBusy = true;
    setAccountControlsEnabled(m_ui, m_state);

    if (m_ui.profileStatusLabel) {
        m_ui.profileStatusLabel->setText("正在修改密码...");
    }

    QJsonObject request;

    request.insert("type", "change_password");
    request.insert("old_password", oldPassword);
    request.insert("new_password", newPassword);

    sendRequest(request);
}


void BackendController::onCloseProfileClicked()
{
    if (m_ui.profileDialog) {
        m_ui.profileDialog->hide();
    }
}


void BackendController::onSendClicked()
{
    // 回答流式生成中或历史会话加载中，忽略本次发送
    if (m_state.assistantActive || m_state.historyBusy) {
        return;
    }

    const QString message =
        m_ui.messageInput->toPlainText().trimmed();
    const bool hasImages = !m_pendingImages.isEmpty();

    if (message.isEmpty() && !hasImages) {
        m_ui.messageInput->setFocus();
        return;
    }

    if (!m_state.connected ||
        m_socket->state() != QAbstractSocket::ConnectedState) {

        appendChatNotice(
            m_ui,
            m_state,
            "尚未连接后端，请先连接",
            "#778595"
        );

        return;
    }

    // 有图片：走 multimodal_hybrid，后端当前只回执、不推理
    if (hasImages) {
        QJsonObject request;

        request.insert("type", "multimodal_hybrid");
        request.insert("user_id", m_state.userId);
        request.insert("sk-key", m_state.skKey);
        request.insert("text", message);

        QJsonArray images;

        for (const PendingImage &image : m_pendingImages) {
            QJsonObject item;

            item.insert("name", image.name);
            item.insert("mime", image.mime);
            item.insert("size", image.byteSize);
            item.insert(
                "data",
                QString::fromLatin1(image.dataBase64)
            );

            images.append(item);
        }

        request.insert("images", images);

        sendRequest(request);

        appendChatUserMessage(
            m_ui,
            m_state,
            message.isEmpty()
                ? QString("（图片 %1 张）")
                      .arg(static_cast<int>(
                          m_pendingImages.size()
                      ))
                : message
        );

        m_ui.messageInput->clear();
        m_ui.messageInput->setFocus();
        clearAttachments();
        m_ui.sendButton->setEnabled(false);
        return;
    }

    // 无图片：保持原有 chat 分支，正常推理
    QJsonObject request;

    request.insert("type", "chat");
    request.insert("user_id", m_state.userId);
    request.insert("sk-key", m_state.skKey);
    request.insert("text", message);

    sendRequest(request);

    appendChatUserMessage(m_ui, m_state, message);

    m_ui.messageInput->clear();
    m_ui.messageInput->setFocus();
    m_ui.sendButton->setEnabled(false);
}


void BackendController::onDisconnectClicked()
{
    if (!m_state.connected) {
        return;
    }

    QJsonObject request;

    request.insert("type", "disconnect");
    request.insert("user_id", m_state.userId);
    request.insert("sk-key", m_state.skKey);

    sendRequest(request);

    m_ui.disconnectButton->setEnabled(false);
    m_ui.sendButton->setEnabled(false);
}


// ============================================================
// 历史会话操作
// ============================================================

bool BackendController::canStartHistoryRequest() const
{
    return m_state.connected &&
           m_socket->state() == QAbstractSocket::ConnectedState &&
           !m_state.assistantActive &&
           !m_state.historyBusy;
}


void BackendController::beginHistoryRequest(
    const QJsonObject &request
)
{
    m_state.historyBusy = true;

    setHistoryControlsEnabled(m_ui, m_state);

    m_ui.sendButton->setEnabled(false);

    sendRequest(request);
}


void BackendController::onNewConversationClicked()
{
    if (!canStartHistoryRequest()) {
        return;
    }

    QJsonObject request;

    request.insert("type", "history_new");
    request.insert("user_id", m_state.userId);
    request.insert("sk-key", m_state.skKey);

    beginHistoryRequest(request);
}


void BackendController::onRefreshHistoryClicked()
{
    if (!canStartHistoryRequest()) {
        return;
    }

    QJsonObject request;

    request.insert("type", "history_list");
    request.insert("user_id", m_state.userId);
    request.insert("sk-key", m_state.skKey);

    beginHistoryRequest(request);
}


void BackendController::onSaveConversationClicked()
{
    if (!canStartHistoryRequest()) {
        return;
    }

    QJsonObject request;

    request.insert("type", "history_save");
    request.insert("user_id", m_state.userId);
    request.insert("sk-key", m_state.skKey);

    beginHistoryRequest(request);
}


void BackendController::onConversationSelected(
    QListWidgetItem *item
)
{
    if (!item || !canStartHistoryRequest()) {
        return;
    }

    const QString conversationId =
        item->data(Qt::UserRole).toString();

    if (conversationId.isEmpty() ||
        conversationId == m_state.currentConversationId) {

        return;
    }

    QJsonObject request;

    request.insert("type", "history_load");
    request.insert("user_id", m_state.userId);
    request.insert("sk-key", m_state.skKey);
    request.insert("conversation_id", conversationId);

    beginHistoryRequest(request);
}


// ============================================================
// Socket 事件
// ============================================================

void BackendController::onSocketConnected()
{
    m_socketFailureNotified = false;

    if (!m_pendingAuthRequest.isEmpty()) {
        const QJsonObject request = m_pendingAuthRequest;

        m_pendingAuthRequest = QJsonObject();

        sendRequest(request);
        return;
    }

    if (!m_state.loggedIn) {
        m_state.authBusy = false;

        setAuthControlsEnabled(m_ui, m_state);
        setAuthStatus(m_ui, "已连接服务器，请登录或注册");
    }
}


void BackendController::onReadyRead()
{
    m_buffer += m_socket->readAll();

    processJsonlBuffer(
        m_buffer,
        [this](const QByteArray &line) {
            QJsonParseError parseError;
            const QJsonDocument doc =
                QJsonDocument::fromJson(line, &parseError);

            if (parseError.error == QJsonParseError::NoError &&
                doc.isObject()) {

                const QJsonObject obj = doc.object();

                if (obj.value("type").toString() == "tool_call_request") {
                    onToolCallRequest(obj);
                    return;
                }
            }

            handleBackendEvent(line, m_ui, m_state);
        }
    );
}


void BackendController::onSocketDisconnected()
{
    m_pendingAuthRequest = QJsonObject();
    m_state.authBusy = false;
    m_buffer.clear();

    clearAttachments();

    if (m_socketFailureNotified) {
        m_socketFailureNotified = false;
        return;
    }

    const bool wasLoggedIn = m_state.loggedIn;

    setBackendUiUnauthenticated(m_ui, m_state);

    setAuthStatus(
        m_ui,
        wasLoggedIn
            ? "与服务器的连接已断开，请重新登录"
            : "与服务器的连接已断开"
    );

    fprintf(stdout, "[Harness] Backend disconnected\n");

    fflush(stdout);
}


void BackendController::onSocketError()
{
    m_pendingAuthRequest = QJsonObject();
    m_state.authBusy = false;
    m_buffer.clear();
    m_socketFailureNotified = true;

    clearAttachments();

    setBackendUiUnauthenticated(m_ui, m_state);

    setAuthStatus(
        m_ui,
        QString("连接错误：%1").arg(m_socket->errorString())
    );

    fprintf(
        stderr,
        "[Harness] Backend connection error: %s\n",
        m_socket->errorString().toUtf8().constData()
    );

    fflush(stderr);
}




void BackendController::onToolCallRequest(const QJsonObject &event)
{
    const QString callId = event.value("call_id").toString().trimmed();
    const QString name = event.value("name").toString().trimmed();
    const QJsonObject args = event.value("args").toObject();

    if (callId.isEmpty() || name.isEmpty()) {
        appendChatNotice(
            m_ui,
            m_state,
            "收到非法 tool_call_request",
            "#FF6B7A"
        );
        return;
    }

    beginToolCallBlock(m_ui, m_state, callId, name, args);

    if (name == "run_windows_command") {
        const QString cmd = args.value("command").toString();

        const auto answer = QMessageBox::question(
            m_ui.chatView,
            QStringLiteral("执行本地命令"),
            QStringLiteral(
                "模型请求在本机执行 PowerShell 命令：\n\n%1\n\n是否允许？"
            ).arg(cmd),
            QMessageBox::Yes | QMessageBox::No,
            QMessageBox::No
        );

        if (answer != QMessageBox::Yes) {
            if (m_state.toolBlocks.contains(callId)) {
                m_state.toolBlocks[callId].status = "denied";
            }

            QJsonObject denied;

            denied.insert("ok", false);
            denied.insert("exit_code", -1);
            denied.insert("timed_out", false);
            denied.insert("duration_ms", 0);
            denied.insert("cwd", "");
            denied.insert("stdout", "");
            denied.insert("stderr", "用户拒绝执行该命令");

            onLocalToolFinished(callId, denied);
            return;
        }
    }

    m_localTools.execute(callId, name, args);
}


void BackendController::onLocalToolFinished(
    const QString &callId,
    const QJsonObject &result
)
{
    finishToolCallBlock(m_ui, m_state, callId, result);

    QJsonObject request;

    request.insert("type", "tool_call_result");
    request.insert("user_id", m_state.userId);
    request.insert("sk-key", m_state.skKey);
    request.insert("call_id", callId);

    for (auto it = result.begin(); it != result.end(); ++it) {
        request.insert(it.key(), it.value());
    }

    sendRequest(request);
}
// ============================================================
// 请求发送
// ============================================================

void BackendController::sendRequest(
    const QJsonObject &request
)
{
    const QByteArray payload =
        QJsonDocument(request).toJson(
            QJsonDocument::Compact
        ) + '\n';

    m_socket->write(payload);
    m_socket->flush();
}
