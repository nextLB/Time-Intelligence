
#ifndef BACKEND_CONTROLLER_H
#define BACKEND_CONTROLLER_H

#include <QByteArray>
#include <QJsonObject>
#include <QList>
#include <QObject>
#include <QPixmap>
#include <QString>

#include "backend_event_handler.h"
#include "local_tools.h"
#include "main_window.h"

class QEvent;
class QImage;
class QJsonObject;
class QListWidgetItem;
class QMimeData;
class QTcpSocket;


// 待发送的图片附件（Base64 与缩略图）
struct PendingImage {
    QString name;
    QString mime;
    QByteArray dataBase64;
    int byteSize = 0;
    QPixmap thumbnail;
};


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

    void onPickImages();
    void addImageFile(const QString &path);
    void addImageData(const QImage &image, const QString &name);
    void addImageFromMime(const QMimeData *mime);
    void renderAttachments();
    void clearAttachments();

    void sendAuthRequest(const QJsonObject &request);

    void onSocketConnected();
    void onReadyRead();
    void onSocketDisconnected();
    void onSocketError();

    bool canStartHistoryRequest() const;
    void beginHistoryRequest(const QJsonObject &request);

    void sendRequest(const QJsonObject &request);

    void onToolCallRequest(const QJsonObject &event);
    void onLocalToolFinished(const QString &callId, const QJsonObject &result);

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
    QList<PendingImage> m_pendingImages;
    LocalToolExecutor m_localTools;
};

#endif // BACKEND_CONTROLLER_H
