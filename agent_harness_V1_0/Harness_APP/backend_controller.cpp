
#include "backend_controller.h"

#include "jsonl_parser.h"

#include <QAbstractSocket>
#include <QDialog>
#include <QEvent>
#include <QInputMethodEvent>
#include <QJsonDocument>
#include <QJsonObject>
#include <QKeyEvent>
#include <QLabel>
#include <QLineEdit>
#include <QListWidget>
#include <QListWidgetItem>
#include <QMessageBox>
#include <QPlainTextEdit>
#include <QPushButton>
#include <QTcpSocket>

#include <cstdio>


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
      m_port(port)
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

    // 拦截输入框按键：Enter 发送，Ctrl+Enter 换行
    refs.messageInput->installEventFilter(this);
}


bool BackendController::eventFilter(
    QObject *watched,
    QEvent *event
)
{
    if (watched != m_ui.messageInput) {
        return QObject::eventFilter(watched, event);
    }

    // 记录输入法预编辑状态，避免中文选词时回车误发送
    if (event->type() == QEvent::InputMethod) {
        auto *inputMethodEvent =
            static_cast<QInputMethodEvent *>(event);

        m_imeComposing =
            !inputMethodEvent->preeditString().isEmpty();

        return QObject::eventFilter(watched, event);
    }

    if (event->type() != QEvent::KeyPress) {
        return QObject::eventFilter(watched, event);
    }

    auto *keyEvent = static_cast<QKeyEvent *>(event);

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

    if (message.isEmpty()) {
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
            handleBackendEvent(line, m_ui, m_state);
        }
    );
}


void BackendController::onSocketDisconnected()
{
    m_pendingAuthRequest = QJsonObject();
    m_state.authBusy = false;
    m_buffer.clear();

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
