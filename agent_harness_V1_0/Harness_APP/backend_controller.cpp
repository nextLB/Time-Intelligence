
#include "backend_controller.h"

#include "jsonl_parser.h"

#include <QAbstractSocket>
#include <QEvent>
#include <QInputMethodEvent>
#include <QJsonDocument>
#include <QJsonObject>
#include <QKeyEvent>
#include <QLabel>
#include <QLineEdit>
#include <QListWidget>
#include <QListWidgetItem>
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

    // 清空上一次连接的界面与历史状态，准备建立新会话
    setBackendUiDisconnected(m_ui, m_state);
    m_ui.chatView->clear();
    m_ui.currentConversationLabel->setText("当前：连接中");

    m_state.skKey = skKey;
    m_socketFailureNotified = false;

    m_reconnectPending = true;
    m_socket->abort();
    m_buffer.clear();

    m_ui.connectButton->setEnabled(false);
    m_ui.disconnectButton->setEnabled(false);
    m_ui.sendButton->setEnabled(false);
    m_ui.userIdLabel->setText("连接中");

    m_socket->connectToHost(m_host, m_port);

    fprintf(stdout, "[Harness] Connecting to backend...\n");

    fflush(stdout);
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

    m_state.expectDisconnect = true;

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
    m_reconnectPending = false;
    m_state.expectDisconnect = false;

    // 输入框是 sk-key 的唯一来源：重连时旧的 disconnected 回调
    // 会清空 state，这里重新读取，避免发出空 key 的请求。
    m_state.skKey = m_ui.skKeyInput->text().trimmed();

    // 模型不在此处选择，由后端 config.py 统一决定
    QJsonObject request;

    request.insert("type", "connect");
    request.insert("sk-key", m_state.skKey);

    sendRequest(request);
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
    // abort() 旧连接触发的过期信号：忽略，避免清空刚输入的状态
    if (m_reconnectPending) {
        m_reconnectPending = false;
        return;
    }

    m_state.expectDisconnect = false;

    const bool wasConnected = m_state.connected;

    setBackendUiDisconnected(m_ui, m_state);

    // 主动断开时后端会先推送 disconnected 事件（已提示过），
    // 这里只在连接意外中断时补充提示，避免重复。
    if (wasConnected && !m_socketFailureNotified) {
        appendChatNotice(
            m_ui,
            m_state,
            "与后端的连接已断开",
            "#778595"
        );
    }

    m_socketFailureNotified = false;

    fprintf(stdout, "[Harness] Backend disconnected\n");

    fflush(stdout);
}


void BackendController::onSocketError()
{
    m_reconnectPending = false;

    // 主动断开后服务端关闭连接，Qt 会报 RemoteHostClosedError，
    // 这属于正常关闭，不向用户显示为错误。
    const bool normalRemoteClose =
        m_socket->error() == QAbstractSocket::RemoteHostClosedError &&
        m_state.expectDisconnect;

    setBackendUiDisconnected(m_ui, m_state);

    if (!m_socketFailureNotified && !normalRemoteClose) {
        m_socketFailureNotified = true;

        appendChatNotice(
            m_ui,
            m_state,
            QString("连接错误：%1")
                .arg(m_socket->errorString()),
            "#FF6B7A"
        );
    }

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
