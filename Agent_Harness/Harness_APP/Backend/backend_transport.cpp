#include "backend_transport.h"

#include "jsonl_parser.h"

#include <QJsonDocument>
#include <QTcpSocket>


// ============================================================
// backend_transport.cpp
//
// 上半部分：上行协议消息构造器。
// 下半部分：BackendTransport 的 TCP/JSONL 实现。
// ============================================================


// ============================================================
//  一、上行协议消息构造器
//
// 每个函数只按后端协议拼一个 QJsonObject，不负责发送。
// 字段名必须与 Agent/engine.py 中 request.get(...) 一致。
// ============================================================

QJsonObject makeConnectRequest(
    const QString &skKey,
    const QString &conversationId,
    const QString &dingtalkUserId,
    int dingtalkDeptId
)
{
    QJsonObject request;

    request.insert("type", "connect");
    request.insert("sk-key", skKey);

    if (!conversationId.isEmpty()) {
        request.insert("conversation_id", conversationId);
    }

    // 新客户端始终携带这两个字段：
    // 空值表示清除账号保存的钉钉身份，改用引擎默认。
    request.insert("dingtalk_user_id", dingtalkUserId);
    request.insert("dingtalk_dept_id", dingtalkDeptId);

    return request;
}


QJsonObject makeChatRequest(
    int userId,
    const QString &skKey,
    const QString &text
)
{
    QJsonObject request;

    request.insert("type", "chat");
    request.insert("user_id", userId);
    request.insert("sk-key", skKey);
    request.insert("text", text);

    return request;
}


QJsonObject makeMultimodalHybridRequest(
    int userId,
    const QString &skKey,
    const QString &text,
    const QJsonArray &images
)
{
    QJsonObject request;

    request.insert("type", "multimodal_hybrid");
    request.insert("user_id", userId);
    request.insert("sk-key", skKey);
    request.insert("text", text);
    request.insert("images", images);

    return request;
}


QJsonObject makeDisconnectRequest(
    int userId,
    const QString &skKey
)
{
    QJsonObject request;

    request.insert("type", "disconnect");
    request.insert("user_id", userId);
    request.insert("sk-key", skKey);

    return request;
}


QJsonObject makeLoginRequest(
    const QString &account,
    const QString &password
)
{
    QJsonObject request;

    request.insert("type", "login");
    request.insert("account", account);
    request.insert("password", password);

    return request;
}


QJsonObject makeRegisterRequest(
    const QString &email,
    const QString &code,
    const QString &username,
    const QString &password
)
{
    QJsonObject request;

    request.insert("type", "register");
    request.insert("email", email);
    request.insert("code", code);
    request.insert("username", username);
    request.insert("password", password);

    return request;
}


QJsonObject makeSendCodeRequest(const QString &email)
{
    QJsonObject request;

    request.insert("type", "send_code");
    request.insert("email", email);

    return request;
}


QJsonObject makeSendResetCodeRequest(const QString &email)
{
    QJsonObject request;

    request.insert("type", "send_reset_code");
    request.insert("email", email);

    return request;
}


QJsonObject makeResetPasswordRequest(
    const QString &email,
    const QString &code,
    const QString &newPassword
)
{
    QJsonObject request;

    request.insert("type", "reset_password");
    request.insert("email", email);
    request.insert("code", code);
    request.insert("new_password", newPassword);

    return request;
}


QJsonObject makeLogoutRequest()
{
    QJsonObject request;

    request.insert("type", "logout");

    return request;
}


QJsonObject makeUpdateProfileRequest(const QString &username)
{
    QJsonObject request;

    request.insert("type", "update_profile");
    request.insert("username", username);

    return request;
}


QJsonObject makeChangePasswordRequest(
    const QString &oldPassword,
    const QString &newPassword
)
{
    QJsonObject request;

    request.insert("type", "change_password");
    request.insert("old_password", oldPassword);
    request.insert("new_password", newPassword);

    return request;
}


QJsonObject makeHistoryListRequest()
{
    QJsonObject request;

    // 账号级历史请求：账号已在 TCP 连接上登录，
    // 不需要 user_id / sk-key，也不依赖模型会话。
    request.insert("type", "history_list");

    return request;
}


QJsonObject makeHistoryLoadRequest(
    const QString &conversationId
)
{
    QJsonObject request;

    request.insert("type", "history_load");
    request.insert("conversation_id", conversationId);

    return request;
}


QJsonObject makeHistoryDeleteRequest(
    const QString &conversationId
)
{
    QJsonObject request;

    request.insert("type", "history_delete");
    request.insert("conversation_id", conversationId);

    return request;
}


QJsonObject makeHistoryExportRequest(
    const QString &conversationId
)
{
    QJsonObject request;

    request.insert("type", "history_export");
    request.insert("conversation_id", conversationId);

    return request;
}


QJsonObject makeHistoryNewRequest(
    int userId,
    const QString &skKey
)
{
    QJsonObject request;

    request.insert("type", "history_new");
    request.insert("user_id", userId);
    request.insert("sk-key", skKey);

    return request;
}


QJsonObject makeHistorySaveRequest(
    int userId,
    const QString &skKey
)
{
    QJsonObject request;

    request.insert("type", "history_save");
    request.insert("user_id", userId);
    request.insert("sk-key", skKey);

    return request;
}


QJsonObject makeToolCallResultRequest(
    int userId,
    const QString &skKey,
    const QString &callId,
    const QJsonObject &result
)
{
    QJsonObject request;

    // 固定字段：协议类型与身份信息
    request.insert("type", "tool_call_result");
    request.insert("user_id", userId);
    request.insert("sk-key", skKey);
    request.insert("call_id", callId);

    // 工具结果字段由 LocalToolExecutor 决定，这里原样合并。
    for (auto it = result.begin(); it != result.end(); ++it) {
        request.insert(it.key(), it.value());
    }

    return request;
}


QJsonObject makeToolConfirmResultRequest(
    int userId,
    const QString &skKey,
    const QString &callId,
    bool confirmed
)
{
    QJsonObject request;

    request.insert("type", "tool_confirm_result");
    request.insert("user_id", userId);
    request.insert("sk-key", skKey);
    request.insert("call_id", callId);
    request.insert("confirmed", confirmed);

    return request;
}


QJsonObject makeFileUploadBeginRequest(
    int userId,
    const QString &skKey,
    const QString &uploadId,
    const QString &conversationId,
    const QString &fileName,
    qint64 fileSize,
    const QString &mime
)
{
    QJsonObject request;

    request.insert("type", "file_upload_begin");
    request.insert("user_id", userId);
    request.insert("sk-key", skKey);
    request.insert("upload_id", uploadId);
    request.insert("conversation_id", conversationId);
    request.insert("file_name", fileName);
    request.insert(
        "file_size",
        static_cast<double>(fileSize)
    );
    request.insert("mime", mime);

    return request;
}


QJsonObject makeFileUploadChunkRequest(
    int userId,
    const QString &skKey,
    const QString &uploadId,
    int index,
    const QByteArray &dataBase64
)
{
    QJsonObject request;

    request.insert("type", "file_upload_chunk");
    request.insert("user_id", userId);
    request.insert("sk-key", skKey);
    request.insert("upload_id", uploadId);
    request.insert("index", index);
    request.insert(
        "data",
        QString::fromLatin1(dataBase64)
    );

    return request;
}


QJsonObject makeFileUploadEndRequest(
    int userId,
    const QString &skKey,
    const QString &uploadId,
    const QString &sha256
)
{
    QJsonObject request;

    request.insert("type", "file_upload_end");
    request.insert("user_id", userId);
    request.insert("sk-key", skKey);
    request.insert("upload_id", uploadId);
    request.insert("sha256", sha256);

    return request;
}


QJsonObject makeFileUploadCancelRequest(
    int userId,
    const QString &skKey,
    const QString &uploadId
)
{
    QJsonObject request;

    request.insert("type", "file_upload_cancel");
    request.insert("user_id", userId);
    request.insert("sk-key", skKey);
    request.insert("upload_id", uploadId);

    return request;
}


// ============================================================
//  钉钉信箱请求构造器
// ============================================================

QJsonObject makeMailboxUnreadCountRequest()
{
    QJsonObject request;

    request.insert("type", "mailbox_unread_count");
    return request;
}


QJsonObject makeMailboxListRequest(
    int limit,
    int offset,
    bool unreadOnly
)
{
    QJsonObject request;

    request.insert("type", "mailbox_list");
    request.insert("limit", limit);
    request.insert("offset", offset);
    request.insert("unread_only", unreadOnly);

    return request;
}


QJsonObject makeMailboxDetailRequest(const QString &eventId)
{
    QJsonObject request;

    request.insert("type", "mailbox_detail");
    request.insert("event_id", eventId);

    return request;
}


QJsonObject makeMailboxMarkReadRequest(const QString &eventId)
{
    QJsonObject request;

    request.insert("type", "mailbox_mark_read");
    request.insert("event_id", eventId);

    return request;
}


QJsonObject makeMailboxMarkAllReadRequest()
{
    QJsonObject request;

    request.insert("type", "mailbox_mark_all_read");
    return request;
}


QJsonObject makeMailboxDeleteRequest(const QString &eventId)
{
    QJsonObject request;

    request.insert("type", "mailbox_delete");
    request.insert("event_id", eventId);

    return request;
}


// ============================================================
//  二、BackendTransport 实现
//
// 这一层只处理字节流：
//   发送：QJsonObject -> 紧凑 JSON + '\n' -> socket
//   接收：socket -> m_buffer -> 按 '\n' 切行 -> jsonLineReceived
// ============================================================

BackendTransport::BackendTransport(QObject *parent)
    : QObject(parent),
      m_socket(new QTcpSocket(this))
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


void BackendTransport::setEndpoint(const QString &host, quint16 port)
{
    m_host = host;
    m_port = port;
}


void BackendTransport::connectToHost()
{
    // 避免重复 connectToHost 导致 Qt 状态警告。
    if (m_socket->state() == QAbstractSocket::UnconnectedState) {
        m_socket->connectToHost(m_host, m_port);
    }
}


void BackendTransport::disconnectFromHost()
{
    if (m_socket->state() != QAbstractSocket::UnconnectedState) {
        m_socket->disconnectFromHost();
    }
}


bool BackendTransport::isConnected() const
{
    return m_socket->state() == QAbstractSocket::ConnectedState;
}


QAbstractSocket::SocketState BackendTransport::socketState() const
{
    return m_socket->state();
}


QString BackendTransport::errorString() const
{
    return m_socket->errorString();
}


void BackendTransport::send(const QJsonObject &request)
{
    // 协议约定：紧凑 JSON，一行一条，末尾必须带 '\n'。
    const QByteArray payload =
        QJsonDocument(request).toJson(
            QJsonDocument::Compact
        ) + '\n';

    m_socket->write(payload);
    m_socket->flush();
}


void BackendTransport::onSocketConnected()
{
    emit connected();
}


void BackendTransport::onReadyRead()
{
    m_buffer += m_socket->readAll();

    // 把缓冲区里所有完整的 JSON 行逐条抛给上层。
    processJsonlBuffer(
        m_buffer,
        [this](const QByteArray &line) {
            emit jsonLineReceived(line);
        }
    );
}


void BackendTransport::onSocketDisconnected()
{
    // 连接断开后清空半包数据，避免下一次连接混入旧数据。
    m_buffer.clear();
    emit disconnected();
}


void BackendTransport::onSocketError()
{
    // 发生错误时丢弃半包数据，避免错误后重连时拼接旧数据。
    m_buffer.clear();

    emit socketError(m_socket->errorString());
}
