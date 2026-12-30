#ifndef BACKEND_CONTROLLER_H
#define BACKEND_CONTROLLER_H

// ============================================================
// backend_controller.h
//
// 客户端“控制层”。
//
// 包含三类对象：
//   1. BackendImageAttachments：图片附件收集、编码、缩略图渲染；
//   2. BackendFileAttachments：文档附件选择与展示；
//   3. BackendController：动作编排、状态持有、传输层回调、工具桥接。
//
// 通信细节在 backend_transport，事件/状态在 backend_event_handler，
// 渲染在 backend_renderer。本模块只负责“什么时候做什么”。
// ============================================================

#include <QByteArray>
#include <QCryptographicHash>
#include <QFile>
#include <QJsonArray>
#include <QJsonObject>
#include <QList>
#include <QObject>
#include <QPixmap>
#include <QString>
#include <QTimer>

#include <functional>

#include "backend_event_handler.h"
#include "backend_file_attachments.h"
#include "backend_tools.h"
#include "backend_transport.h"
#include "local_tools.h"
#include "main_window.h"
#include "ui_theme.h"

class QEvent;
class QImage;
class QLabel;
class QListWidgetItem;
class QMimeData;
class QProgressBar;
class QWidget;
class WorkOrderDialog;
class MailboxDialog;


// ============================================================
//  图片附件
// ============================================================

// 一张待发送的图片
struct PendingImage
{
    QString name;            // 文件名（含扩展名）
    QString mime;            // image/png 或 image/jpeg
    QByteArray dataBase64;   // Base64 编码后的图片数据
    int byteSize = 0;        // 编码后的字节数
    QPixmap thumbnail;       // 64x64 缩略图
};


// 图片附件管理器
//
// 负责：收集图片、缩放/压缩、Base64 编码、附件栏渲染、
//       转换成 multimodal_hybrid 请求所需的 images 数组。
class BackendImageAttachments : public QObject
{
    Q_OBJECT

public:
    // 出错时向上层报告一条提示（Controller 转成聊天区红色提示）。
    using NoticeCallback = std::function<void(const QString &message)>;

    explicit BackendImageAttachments(
        QObject *parent = nullptr,
        NoticeCallback notice = nullptr
    );

    // 绑定附件栏容器；绑定后立即渲染一次。
    void setContainer(QWidget *attachmentBar);

    // 绑定外层滚动容器（可选）；附件栏显示/隐藏时同步控制它。
    void setScrollContainer(QWidget *scroll);

    // 从本地文件加载图片。
    void addFile(const QString &path);

    // 直接添加一张已加载的图片。
    void addImage(const QImage &image, const QString &name);

    // 从 MIME 数据提取图片（剪贴板/拖拽）。
    void addFromMime(const QMimeData *mime);

    // 清空全部附件并刷新界面。
    void clear();

    bool isEmpty() const;
    int count() const;

    // 转换成 images 数组：name / mime / size / data。
    QJsonArray toJson() const;

private:
    void render();
    void notify(const QString &message);

    QWidget *m_attachmentBar = nullptr;  // 附件栏容器（不拥有）
    QWidget *m_scrollContainer = nullptr; // 外层滚动容器（不拥有）
    QList<PendingImage> m_images;        // 当前待发送图片
    NoticeCallback m_notice;             // 错误提示回调
};


// ============================================================
//  总控制器
// ============================================================
class BackendController : public QObject
{
public:
    // host/port 为 Python 引擎地址，例如 127.0.0.1:9000。
    explicit BackendController(
        const QString &host,
        quint16 port,
        QObject *parent = nullptr
    );

    // 绑定 MainWindow 提供的控件引用，并连接按钮信号。
    void bindUi(const BackendUiRefs &refs);

    // 应用退出时主动断开 TCP。
    void disconnectFromHost();

protected:
    // 输入框：Enter 发送、Ctrl+Enter 换行、输入法预编辑保护、
    // 图片拖拽/粘贴收集。
    bool eventFilter(QObject *watched, QEvent *event) override;

private:
    // 当前文件上传状态（同一时间最多一个）。
    struct ActiveUpload
    {
        QString uploadId;
        PendingFile file;
        QFile fileHandle;
        QCryptographicHash hash{QCryptographicHash::Sha256};
        qint64 chunkSize = 0;
        qint64 received = 0;
        int nextIndex = 0;
        bool finishing = false;
        bool valid = false;
    };

    // ---------------- 模型会话动作 ----------------
    void onConnectClicked();
    void onSendClicked();
    void onDisconnectClicked();

    // ---------------- 登录 / 注册动作 ----------------
    void onLoginClicked();
    void onRegisterClicked();
    void onSendCodeClicked();
    void onDingTalkLoginClicked();
    void pollDingTalkLoginStatus();
    void updateDingTalkBindingLabel();
    void requestDingTalkBinding();
    void handleDingTalkAuthEvent(const QJsonObject &event);

    // ---------------- 忘记密码 / 重置密码 ----------------
    void onForgotPasswordClicked();
    void onSendResetCodeClicked();
    void onResetPasswordClicked();
    void onResetPasswordCancelled();

    // 重置密码请求统一入口：未连接时先建连并暂存请求。
    void sendResetRequest(const QJsonObject &request);

    // 认证请求统一入口：未连接时先建连并暂存请求。
    void sendAuthRequest(const QJsonObject &request);

    // ---------------- 个人信息动作 ----------------
    void onProfileClicked();
    void onLogoutClicked();
    void onSaveProfileClicked();
    void onChangePasswordClicked();
    void onCloseProfileClicked();

    // ---------------- 历史会话动作 ----------------
    void onNewConversationClicked();
    void onWorkOrderClicked();
    void onMailboxClicked();
    void requestMailboxUnreadCount();
    void updateMailboxBadge(int count);
    void onRefreshHistoryClicked();
    void onSaveConversationClicked();
    void onConversationSelected(QListWidgetItem *item);

    // 历史请求前置检查与统一发送。
    bool canStartHistoryRequest() const;
    bool canStartSessionHistoryRequest() const;
    void beginHistoryRequest(const QJsonObject &request);

    // 登录成功后主动拉取历史列表，并自动打开最近一条。
    void requestHistoryAfterLogin();
    void maybeAutoLoadLatestConversation(const QJsonObject &event);

    // 删除 / 导出单条历史会话。
    void onDeleteConversationRequested(
        const QString &conversationId
    );
    void onExportConversationRequested(
        const QString &conversationId,
        const QString &format
    );
    void onHistoryExported(const QJsonObject &event);

    // ---------------- 图片附件 ----------------
    void onPickImages();

    // ---------------- 文件上传 ----------------
    void onPickDocument(
        const QString &title,
        const QString &filter
    );
    void collectDroppedFiles(const QMimeData *mime);

    // 依次上传上传队列中的下一个文件（当前文件状态在 m_upload）。
    void startNextFileUpload();
    // 开始上传单个文件；失败时通过 abortFileUpload 收尾并返回 false。
    bool startSingleFileUpload(const PendingFile &file);
    // 整批文件上传完成后，发送暂存的文字/图片请求。
    void sendPendingAfterUpload();
    void sendNextUploadChunk();
    void finishFileUpload();
    void cancelFileUpload();
    void abortFileUpload(
        const QString &reason,
        bool notifyServer,
        bool userCancelled = false
    );
    void handleFileUploadEvent(const QJsonObject &event);
    void resetUploadState();
    void setUploadBusy(bool busy);
    void updateUploadProgress(qint64 received, qint64 total);
    qint64 uploadTotalChunks() const;

    // ---------------- sk-key 文件加载 ----------------
    void onLoadKeyClicked();

    // ---------------- 本地账号记忆 ----------------
    // 重建“已保存账号”下拉框。
    void refreshSavedAccounts();

    // 选中某个已保存账号，并填充登录表单。
    void applySavedAccountToLoginForm(int accountId);

    // 下拉框选择变化：填充账号/密码。
    void onSavedAccountSelected(int index);

    // 删除当前选中的本地账号记忆。
    void onDeleteSavedAccountClicked();

    // 登录/注册成功后保存账号与密码。
    void rememberCredentialAfterAuth(int accountId);

    // 修改用户名 / 密码成功后同步本地账号簿。
    void syncSavedAccountAfterProfileChange();
    void syncSavedAccountAfterPasswordChange();

    // 当前下拉框选中的账号 ID；未选中时返回 0。
    int selectedSavedAccountId() const;

    // ---------------- 传输层回调 ----------------
    void onTransportConnected();
    void onTransportDisconnected();
    void onTransportError(const QString &message);
    void onJsonLineReceived(const QByteArray &line);

    // ---------------- 请求发送 ----------------
    void sendRequest(const QJsonObject &request);

    // ---------------- 客户端工具桥 ----------------
    void onToolCallRequest(const QJsonObject &event);
    void onLocalToolFinished(
        const QString &callId,
        const QJsonObject &result
    );

    // 引擎侧工具执行前的用户确认弹窗。
    void onToolConfirmRequest(const QJsonObject &event);

    // 引擎执行状态与引擎侧工具进度。
    void onEngineStatus(const QJsonObject &event);
    void onEngineToolStarted(const QJsonObject &event);
    void onEngineToolProgress(const QJsonObject &event);
    void onEngineToolFinished(const QJsonObject &event);

    // ---------------- 主题切换（纯 UI） ----------------
    // 只更新 QPalette/QSS 并请求聊天区本地重绘；
    // 不修改任何请求、事件或连接逻辑。
    void applyAppTheme(AppTheme theme);

private:
    BackendTransport m_transport;           // TCP 传输层
    BackendUiRefs m_ui;                     // 全部控件引用
    BackendState m_state;                   // 客户端运行状态
    BackendImageAttachments m_images;       // 图片附件管理
    BackendFileAttachments m_files;         // 文件附件管理
    ActiveUpload m_upload;                  // 当前文件上传状态
    QTimer m_uploadTimeoutTimer;            // 上传超时定时器

    // 批量上传队列（一次可多选多个文档，逐个串行上传）。
    QList<PendingFile> m_uploadQueue;       // 尚未开始上传的文件队列
    int m_uploadBatchTotal = 0;             // 本批文件总数
    int m_uploadBatchIndex = 0;             // 当前上传的是第几个（1 起始）

    // 文件全部上传完成后待发送的内容（文字 + 图片）。
    QString m_pendingChatText;
    QJsonArray m_pendingChatImages;
    int m_pendingImageCount = 0;

    // 登录 / 注册请求发出前暂存的凭据。
    // 只有服务端确认成功后，才写入本地账号簿。
    struct PendingCredential
    {
        QString identifier;
        QString password;
        bool rememberPassword = false;
        bool valid = false;
    };

    bool m_socketFailureNotified = false;   // 避免 error + disconnected 重复提示
    bool m_imeComposing = false;            // 中文输入法是否正在预编辑
    bool m_placeholderHiddenForIme = false; // 预编辑期间是否临时清空了 placeholder
    QString m_placeholderBackup;            // 预编辑前的 placeholder 原文
    QJsonObject m_pendingAuthRequest;       // 未连接时暂存的认证请求
    QJsonObject m_pendingResetRequest;      // 未连接时暂存的重置密码请求
    QString m_lastKeyDir;                   // 上次选择 sk-key 文件的目录

    SavedAccountStore m_savedAccounts;      // 本地账号簿
    PendingCredential m_pendingCredential;  // 待保存的登录凭据

    QString m_pendingNewPassword;           // 待同步的新密码
    bool m_hasPendingNewPassword = false;

    // 登录后自动加载最近一条历史对话。
    bool m_autoLoadLatestHistory = false;

    // 本次 connect 希望继续的会话 ID；为空表示新建对话。
    QString m_connectConversationId;

    // 等待服务端返回的导出请求。
    struct PendingExport
    {
        QString conversationId;
        QString format;
        QString filePath;
        bool valid = false;
    };

    PendingExport m_pendingExport;
    QString m_dingTalkAuthState;
    QString m_dingTalkBoundUserId;
    QString m_dingTalkBoundName;
    QTimer m_dingTalkAuthPollTimer;

    LocalToolExecutor m_localTools;         // 客户端工具执行器
    WorkOrderDialog *m_workOrderDialog = nullptr; // App 内工单窗口
    MailboxDialog *m_mailboxDialog = nullptr;     // 钉钉信箱窗口
};

#endif // BACKEND_CONTROLLER_H
