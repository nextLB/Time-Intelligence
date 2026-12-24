#ifndef BACKEND_TRANSPORT_H
#define BACKEND_TRANSPORT_H

// ============================================================
// backend_transport.h
//
// 传输层 + 协议层。
//
// 这个模块只关心“字节怎么进出”和“请求字段长什么样”：
//   1. BackendTransport：TCP 连接、收包缓冲、JSONL 分帧、
//      把 QJsonObject 序列化成一行 JSON 发出去；
//   2. makeXxxRequest：所有客户端上行请求的字段构造器。
//
// 它不解释事件语义，不操作界面，也不依赖 Controller。
// 后续如果要把 TCP 换成 WebSocket/HTTP，只需要替换本模块。
// ============================================================

#include <QAbstractSocket>
#include <QByteArray>
#include <QJsonArray>
#include <QJsonObject>
#include <QObject>
#include <QString>

class QTcpSocket;


// ============================================================
//  TCP 传输类
// ============================================================
class BackendTransport : public QObject
{
    Q_OBJECT

public:
    explicit BackendTransport(QObject *parent = nullptr);

    // 设置后端引擎地址，例如 127.0.0.1:9000。
    void setEndpoint(const QString &host, quint16 port);

    // 建立连接；只在 UnconnectedState 时真正发起。
    void connectToHost();

    // 主动断开；只在非 UnconnectedState 时调用。
    void disconnectFromHost();

    // 当前是否处于 ConnectedState。
    bool isConnected() const;

    // 暴露底层 socket 状态，供上层判断 UnconnectedState。
    QAbstractSocket::SocketState socketState() const;

    // 最近一次 socket 错误描述。
    QString errorString() const;

    // 发送一个 JSON 请求：Compact JSON + '\n'。
    void send(const QJsonObject &request);

signals:
    // TCP 连接建立
    void connected();

    // TCP 连接断开
    void disconnected();

    // socket 发生错误（参数为可读错误信息）
    void socketError(const QString &message);

    // 收到一条完整的 JSONL 行（不含换行符）
    void jsonLineReceived(const QByteArray &line);

private:
    void onSocketConnected();
    void onReadyRead();
    void onSocketDisconnected();
    void onSocketError();

private:
    QTcpSocket *m_socket = nullptr;   // 底层 socket
    QByteArray m_buffer;              // 收包缓冲区
    QString m_host;                   // 后端地址
    quint16 m_port = 0;               // 后端端口
};


// ============================================================
//  上行协议消息构造器
//
// 字段名必须与 Agent/engine.py 中 request.get(...) 保持一致。
// 这些函数只返回 QJsonObject，不负责发送。
// ============================================================

// connect：建立模型会话。sk-key 为用户输入的 DeepSeek API Key。
// conversationId 非空时，表示连接后继续该历史会话。
// dingtalkUserId / dingtalkDeptId 为当前账号保存的钉钉默认身份；
// 空字符串 / 0 表示清除保存值，改用引擎默认。
QJsonObject makeConnectRequest(
    const QString &skKey,
    const QString &conversationId = QString(),
    const QString &dingtalkUserId = QString(),
    int dingtalkDeptId = 0
);

// chat：发送一条纯文本消息。
QJsonObject makeChatRequest(
    int userId,
    const QString &skKey,
    const QString &text
);

// multimodal_hybrid：发送文本 + 图片（Base64）。
// images 每项包含 name / mime / size / data。
QJsonObject makeMultimodalHybridRequest(
    int userId,
    const QString &skKey,
    const QString &text,
    const QJsonArray &images
);

// disconnect：结束模型会话，保留 TCP 与登录态。
QJsonObject makeDisconnectRequest(
    int userId,
    const QString &skKey
);

// login：邮箱或用户名 + 密码登录。
QJsonObject makeLoginRequest(
    const QString &account,
    const QString &password
);

// register：使用邮箱验证码注册。
QJsonObject makeRegisterRequest(
    const QString &email,
    const QString &code,
    const QString &username,
    const QString &password
);

// send_code：发送注册验证码。
QJsonObject makeSendCodeRequest(const QString &email);

// send_reset_code：发送重置密码验证码（未登录状态）。
QJsonObject makeSendResetCodeRequest(const QString &email);

// reset_password：邮箱验证码重置密码（未登录状态）。
QJsonObject makeResetPasswordRequest(
    const QString &email,
    const QString &code,
    const QString &newPassword
);

// logout：退出登录，保留 TCP。
QJsonObject makeLogoutRequest();

// update_profile：修改用户名。
QJsonObject makeUpdateProfileRequest(const QString &username);

// change_password：修改密码，需要原密码。
QJsonObject makeChangePasswordRequest(
    const QString &oldPassword,
    const QString &newPassword
);

// history_list：请求历史会话列表（账号级，不依赖 sk-key）。
QJsonObject makeHistoryListRequest();

// history_load：加载指定会话（账号级，不依赖 sk-key）。
QJsonObject makeHistoryLoadRequest(
    const QString &conversationId
);

// history_delete：删除指定会话（账号级，不依赖 sk-key）。
QJsonObject makeHistoryDeleteRequest(
    const QString &conversationId
);

// history_export：读取指定会话的完整数据（账号级，不依赖 sk-key）。
QJsonObject makeHistoryExportRequest(
    const QString &conversationId
);

// history_new：新建会话（需要模型会话，后端会先保存当前会话）。
QJsonObject makeHistoryNewRequest(
    int userId,
    const QString &skKey
);

// history_save：手动保存当前会话（需要模型会话）。
QJsonObject makeHistorySaveRequest(
    int userId,
    const QString &skKey
);

// tool_call_result：把 App 侧工具执行结果回传给引擎。
QJsonObject makeToolCallResultRequest(
    int userId,
    const QString &skKey,
    const QString &callId,
    const QJsonObject &result
);

// tool_confirm_result：把 App 对引擎侧工具确认弹窗的回应回传给引擎。
QJsonObject makeToolConfirmResultRequest(
    int userId,
    const QString &skKey,
    const QString &callId,
    bool confirmed
);

// file_upload_begin：开始上传一个文件（支持 PDF/TXT/CSV/DOCX/PPTX/XLSX/XLS）。
QJsonObject makeFileUploadBeginRequest(
    int userId,
    const QString &skKey,
    const QString &uploadId,
    const QString &conversationId,
    const QString &fileName,
    qint64 fileSize,
    const QString &mime
);

// file_upload_chunk：上传一个 Base64 分片。
QJsonObject makeFileUploadChunkRequest(
    int userId,
    const QString &skKey,
    const QString &uploadId,
    int index,
    const QByteArray &dataBase64
);

// file_upload_end：结束上传，附带 SHA-256。
QJsonObject makeFileUploadEndRequest(
    int userId,
    const QString &skKey,
    const QString &uploadId,
    const QString &sha256
);

// file_upload_cancel：取消上传。
QJsonObject makeFileUploadCancelRequest(
    int userId,
    const QString &skKey,
    const QString &uploadId
);

// ============================================================
//  钉钉信箱（账号级请求：需先登录 App 账号，不依赖 sk-key）
// ============================================================

// mailbox_unread_count：查询当前绑定钉钉身份下的未读邮件数。
QJsonObject makeMailboxUnreadCountRequest();

// mailbox_list：查询信箱列表（limit 1-100，offset 偏移，unreadOnly 仅未读）。
QJsonObject makeMailboxListRequest(
    int limit = 50,
    int offset = 0,
    bool unreadOnly = false
);

// mailbox_detail：查询单封邮件详情（含表单字段）。
QJsonObject makeMailboxDetailRequest(const QString &eventId);

// mailbox_mark_read：标记单封邮件已读。
QJsonObject makeMailboxMarkReadRequest(const QString &eventId);

// mailbox_mark_all_read：全部标记已读。
QJsonObject makeMailboxMarkAllReadRequest();

// mailbox_delete：删除（软删除）单封邮件。
QJsonObject makeMailboxDeleteRequest(const QString &eventId);

#endif // BACKEND_TRANSPORT_H
