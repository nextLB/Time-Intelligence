
#ifndef BACKEND_CONTROLLER_H
#define BACKEND_CONTROLLER_H

#include <QByteArray>
#include <QJsonObject>
#include <QObject>
#include <QString>

#include "backend_event_handler.h"
#include "main_window.h"

class QEvent;
class QJsonObject;
class QListWidgetItem;
class QTcpSocket;


// 负责与 Python 引擎建立 TCP 连接并收发 JSONL 协议
class BackendController : public QObject
{
public:
    explicit BackendController(
        const QString &host,
        quint16 port,
        QObject *parent = nullptr
    );

    void bindUi(const BackendUiRefs &refs);

    void disconnectFromHost();

protected:
    // 处理输入框回车发送 / Ctrl+Enter 换行
    bool eventFilter(QObject *watched, QEvent *event) override;

private:
    void onConnectClicked();
    void onSendClicked();
    void onDisconnectClicked();

    void onLoginClicked();
    void onRegisterClicked();
    void onSendCodeClicked();

    void onProfileClicked();
    void onLogoutClicked();
    void onSaveProfileClicked();
    void onChangePasswordClicked();
    void onCloseProfileClicked();

    void onNewConversationClicked();
    void onRefreshHistoryClicked();
    void onSaveConversationClicked();
    void onConversationSelected(QListWidgetItem *item);

    void sendAuthRequest(const QJsonObject &request);

    void onSocketConnected();
    void onReadyRead();
    void onSocketDisconnected();
    void onSocketError();

    bool canStartHistoryRequest() const;
    void beginHistoryRequest(const QJsonObject &request);

    void sendRequest(const QJsonObject &request);

private:
    QTcpSocket *m_socket = nullptr;
    BackendUiRefs m_ui;
    BackendState m_state;
    QByteArray m_buffer;
    QString m_host;
    quint16 m_port = 0;
    bool m_socketFailureNotified = false;
    bool m_imeComposing = false;
    QJsonObject m_pendingAuthRequest;
};

#endif // BACKEND_CONTROLLER_H
