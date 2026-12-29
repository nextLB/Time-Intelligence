#include "backend_controller.h"

#include "backend_event_handler.h"
#include "backend_mailbox.h"
#include "backend_renderer.h"
#include "backend_tools.h"
#include "backend_work_order.h"
#include "client_config.h"

#include <QAbstractButton>
#include <QAbstractScrollArea>
#include <QAbstractSocket>
#include <QAction>
#include <QApplication>
#include <QBuffer>
#include <QCheckBox>
#include <QClipboard>
#include <QComboBox>
#include <QDialog>
#include <QDesktopServices>
#include <QDir>
#include <QDragEnterEvent>
#include <QDragMoveEvent>
#include <QDropEvent>
#include <QEvent>
#include <QFile>
#include <QFileDialog>
#include <QFileInfo>
#include <QFontMetrics>
#include <QHBoxLayout>
#include <QImage>
#include <QInputMethodEvent>
#include <QJsonArray>
#include <QJsonDocument>
#include <QJsonObject>
#include <QJsonParseError>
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
#include <QProgressBar>
#include <QPushButton>
#include <QRegularExpression>
#include <QSignalBlocker>
#include <QStringList>
#include <QTextEdit>
#include <QUrl>
#include <QUuid>
#include <QVBoxLayout>
#include <QWidget>

#include <cstdio>
#include <utility>


// ============================================================
// backend_controller.cpp
//
// 上半部分：BackendImageAttachments 图片附件管理。
// 下半部分：BackendController 动作编排与传输回调。
//
// 说明：
//   - 本次界面改版只调整控件摆放与显示颜色；
//   - 连接、发送、历史、工具等现有动作逻辑保持不变；
//   - 主题切换仅更新 QPalette/QSS 与本地聊天区重绘。
// ============================================================


// ============================================================
//  一、图片附件
// ============================================================

namespace {
// 客户端可调参数统一在 client_config.h 中维护，
// 这里仅保留别名便于本文件内引用。
constexpr int kMaxImages = ClientConfig::kMaxImages;
constexpr qint64 kMaxImageBytes = ClientConfig::kMaxImageBytes;
constexpr int kMaxImageEdge = ClientConfig::kMaxImageEdge;
constexpr qint64 kMaxImageTotalBytes =
    ClientConfig::kMaxImageTotalBytes;

// sk-key 最短长度（参考密钥为 sk- + 32 位）。
constexpr int kMinSkKeyLength = ClientConfig::kMinSkKeyLength;

// 文件上传超时（毫秒）。
constexpr int kUploadResponseTimeoutMs =
    ClientConfig::kUploadResponseTimeoutMs;
constexpr int kUploadFinishTimeoutMs =
    ClientConfig::kUploadFinishTimeoutMs;


// 从文件文本里提取 sk-key：取首个非空、非注释行，并做格式校验。
bool extractSkKey(
    const QString &fileText,
    QString *outKey,
    QString *outError
)
{
    QString text = fileText;

    // 去掉可能存在的 UTF-8 BOM。
    if (!text.isEmpty() && text.at(0) == QChar(0xFEFF)) {
        text.remove(0, 1);
    }

    QString candidate;

    const QStringList lines =
        text.split(QRegularExpression("[\r\n]+"));

    for (const QString &line : lines) {
        const QString trimmed = line.trimmed();

        if (trimmed.isEmpty()) {
            continue;
        }

        if (trimmed.startsWith('#') ||
            trimmed.startsWith("//")) {
            continue;
        }

        candidate = trimmed;
        break;
    }

    if (candidate.isEmpty()) {
        *outError = "文件中没有可用的 sk-key";
        return false;
    }

    // 兼容 "sk-key=sk-xxx" / "sk-key: sk-xxx" 写法。
    const int eq = candidate.indexOf('=');
    if (eq > 0 &&
        candidate.left(eq).trimmed().compare(
            "sk-key", Qt::CaseInsensitive) == 0) {
        candidate = candidate.mid(eq + 1).trimmed();
    }

    static const QRegularExpression pattern(
        QString("^sk-[A-Za-z0-9_-]{%1,}$")
            .arg(kMinSkKeyLength)
    );

    if (!pattern.match(candidate).hasMatch()) {
        *outError = "sk-key 格式不正确（应为 sk- 开头的密钥）";
        return false;
    }

    *outKey = candidate;
    return true;
}


// 读取本地文件并解析出 sk-key。
bool loadSkKeyFromFile(
    const QString &path,
    QString *outKey,
    QString *outError
)
{
    QFile file(path);

    if (!file.open(QIODevice::ReadOnly)) {
        *outError = QString("无法打开文件：%1")
                        .arg(file.errorString());
        return false;
    }

    const QByteArray raw = file.readAll();
    file.close();

    QString text = QString::fromUtf8(raw);

    // 非 UTF-8 文本时回退到本地编码。
    if (text.isEmpty() && !raw.isEmpty()) {
        text = QString::fromLocal8Bit(raw);
    }

    return extractSkKey(text, outKey, outError);
}

}


BackendImageAttachments::BackendImageAttachments(
    QObject *parent,
    NoticeCallback notice
)
    : QObject(parent),
      m_notice(std::move(notice))
{
}


void BackendImageAttachments::setContainer(QWidget *attachmentBar)
{
    m_attachmentBar = attachmentBar;
    render();
}


void BackendImageAttachments::setScrollContainer(QWidget *scroll)
{
    m_scrollContainer = scroll;
    render();
}


void BackendImageAttachments::addFile(const QString &path)
{
    if (m_images.size() >= kMaxImages) {
        notify(QString("最多添加 %1 张图片").arg(kMaxImages));
        return;
    }

    const QImage image(path);

    if (image.isNull()) {
        notify("无法读取该图片：" + QFileInfo(path).fileName());
        return;
    }

    addImage(image, QFileInfo(path).fileName());
}


void BackendImageAttachments::addImage(
    const QImage &source,
    const QString &name
)
{
    if (source.isNull()) {
        return;
    }

    if (m_images.size() >= kMaxImages) {
        notify(QString("最多添加 %1 张图片").arg(kMaxImages));
        return;
    }

    // 控制送入模型的图片尺寸：长边不超过 1568。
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

    // 有透明通道用 PNG，否则用体积更小的 JPEG。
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
        notify("图片编码失败：" + name);
        return;
    }

    if (bytes.size() > kMaxImageBytes) {
        notify("图片过大，请选择更小的图片");
        return;
    }

    // 单条消息图片总大小上限（与后端 MULTIMODAL_MAX_TOTAL_BYTES 保持一致）。
    qint64 totalBytes = bytes.size();

    for (const PendingImage &existing : m_images) {
        totalBytes += existing.byteSize;
    }

    if (totalBytes > kMaxImageTotalBytes) {
        notify(
            QString("图片总大小超过上限（%1MB），请移除部分图片")
                .arg(kMaxImageTotalBytes / (1024 * 1024))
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

    m_images.append(item);
    render();
}


void BackendImageAttachments::addFromMime(const QMimeData *mime)
{
    if (!mime) {
        return;
    }

    // 只处理剪贴板/拖拽中的图片数据。
    // 本地文件 URL 由 BackendController::collectDroppedFiles
    // 按扩展名分流，避免文档文件被当作图片读取。
    if (mime->hasImage()) {
        const QImage image = qvariant_cast<QImage>(
            mime->imageData()
        );

        if (!image.isNull()) {
            addImage(image, "clipboard.png");
        }
    }
}


void BackendImageAttachments::clear()
{
    m_images.clear();
    render();
}


bool BackendImageAttachments::isEmpty() const
{
    return m_images.isEmpty();
}


int BackendImageAttachments::count() const
{
    return m_images.size();
}


QJsonArray BackendImageAttachments::toJson() const
{
    QJsonArray images;

    for (const PendingImage &image : m_images) {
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

    return images;
}


void BackendImageAttachments::render()
{
    if (!m_attachmentBar) {
        return;
    }

    auto *layout = qobject_cast<QHBoxLayout *>(
        m_attachmentBar->layout()
    );

    if (!layout) {
        return;
    }

    // 清空旧控件。deleteLater 避免在点击事件处理过程中
    // 直接销毁按钮自身。
    while (QLayoutItem *child = layout->takeAt(0)) {
        if (QWidget *widget = child->widget()) {
            widget->deleteLater();
        }

        delete child;
    }

    if (m_images.isEmpty()) {
        m_attachmentBar->hide();

        if (m_scrollContainer) {
            m_scrollContainer->hide();
        }

        return;
    }

    for (int i = 0; i < m_images.size(); ++i) {
        const PendingImage &image = m_images.at(i);

        auto *thumbWrap = new QWidget(m_attachmentBar);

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

        // 以 this 作为连接上下文：管理器销毁后连接自动失效。
        QObject::connect(
            remove,
            &QPushButton::clicked,
            this,
            [this, i]() {
                if (i >= 0 && i < m_images.size()) {
                    m_images.removeAt(i);
                    render();
                }
            }
        );

        thumbLayout->addWidget(thumb);
        thumbLayout->addWidget(remove);
        layout->addWidget(thumbWrap);
    }

    layout->addStretch(1);
    m_attachmentBar->show();

    if (m_scrollContainer) {
        m_scrollContainer->show();
    }
}


void BackendImageAttachments::notify(const QString &message)
{
    if (m_notice) {
        m_notice(message);
    }
}


// ============================================================
//  二、BackendController 构造与界面绑定
// ============================================================

BackendController::BackendController(
    const QString &host,
    quint16 port,
    QObject *parent
)
    : QObject(parent),
      m_transport(this),
      // 图片附件出错时，统一转成聊天区的红色提示。
      m_images(
          this,
          [this](const QString &message) {
              appendChatNotice(
                  m_ui,
                  m_state,
                  message,
                  themeColors(currentTheme()).error
              );
          }
      ),
      m_files(
          this,
          [this](const QString &message) {
              appendChatNotice(
                  m_ui,
                  m_state,
                  message,
                  themeColors(currentTheme()).error
              );
          }
      ),
      m_localTools(this)
{
    m_transport.setEndpoint(host, port);

    // 传输层信号 -> 控制器回调
    QObject::connect(
        &m_transport,
        &BackendTransport::connected,
        this,
        [this]() { onTransportConnected(); }
    );

    QObject::connect(
        &m_transport,
        &BackendTransport::disconnected,
        this,
        [this]() { onTransportDisconnected(); }
    );

    QObject::connect(
        &m_transport,
        &BackendTransport::socketError,
        this,
        [this](const QString &message) {
            onTransportError(message);
        }
    );

    QObject::connect(
        &m_transport,
        &BackendTransport::jsonLineReceived,
        this,
        [this](const QByteArray &line) {
            onJsonLineReceived(line);
        }
    );

    // 本地工具输出：直接转发给聊天区工具块渲染。
    QObject::connect(
        &m_localTools,
        &LocalToolExecutor::output,
        this,
        [this](const QString &callId, const QString &chunk, bool isStderr) {
            appendToolCallOutput(m_ui, m_state, callId, chunk, isStderr);
        }
    );

    // 本地工具结束：更新工具块并回传后端。
    QObject::connect(
        &m_localTools,
        &LocalToolExecutor::finished,
        this,
        [this](const QString &callId, const QJsonObject &result) {
            onLocalToolFinished(callId, result);
        }
    );

    // 文件上传：等服务端确认/分片/保存的超时保护。
    m_uploadTimeoutTimer.setSingleShot(true);

    QObject::connect(
        &m_uploadTimeoutTimer,
        &QTimer::timeout,
        this,
        [this]() {
            abortFileUpload(
                "等待服务器响应超时",
                true
            );
        }
    );
}


void BackendController::bindUi(const BackendUiRefs &refs)
{
    m_ui = refs;

    m_dingTalkAuthPollTimer.setInterval(
        ClientConfig::kDingTalkAuthPollIntervalMs
    );
    QObject::connect(
        &m_dingTalkAuthPollTimer,
        &QTimer::timeout,
        this,
        [this]() { pollDingTalkLoginStatus(); }
    );

    // 附件管理器绑定附件栏容器。
    m_images.setContainer(refs.attachmentBar);
    m_images.setScrollContainer(refs.attachmentScroll);
    m_files.setContainer(refs.fileAttachmentBar);
    m_files.setScrollContainer(refs.fileAttachmentScroll);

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
        refs.loadKeyButton,
        &QPushButton::clicked,
        this,
        [this]() { onLoadKeyClicked(); }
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

    // 回车键：登录页账号框跳到密码框，密码框直接登录；
    // 注册页按邮箱→验证码→用户名→密码顺序跳转，最后一格提交注册。
    QObject::connect(
        refs.loginAccountInput,
        &QLineEdit::returnPressed,
        this,
        [this]() { m_ui.loginPasswordInput->setFocus(); }
    );

    QObject::connect(
        refs.loginPasswordInput,
        &QLineEdit::returnPressed,
        this,
        [this]() { onLoginClicked(); }
    );

    QObject::connect(
        refs.registerEmailInput,
        &QLineEdit::returnPressed,
        this,
        [this]() { m_ui.registerCodeInput->setFocus(); }
    );

    QObject::connect(
        refs.registerCodeInput,
        &QLineEdit::returnPressed,
        this,
        [this]() { m_ui.registerUsernameInput->setFocus(); }
    );

    QObject::connect(
        refs.registerUsernameInput,
        &QLineEdit::returnPressed,
        this,
        [this]() { m_ui.registerPasswordInput->setFocus(); }
    );

    QObject::connect(
        refs.registerPasswordInput,
        &QLineEdit::returnPressed,
        this,
        [this]() { onRegisterClicked(); }
    );

    QObject::connect(
        refs.sendCodeButton,
        &QPushButton::clicked,
        this,
        [this]() { onSendCodeClicked(); }
    );

    // 忘记密码 / 重置密码弹窗
    if (refs.forgotPasswordButton) {
        QObject::connect(
            refs.forgotPasswordButton,
            &QPushButton::clicked,
            this,
            [this]() { onForgotPasswordClicked(); }
        );
    }

    if (refs.resetSendCodeButton) {
        QObject::connect(
            refs.resetSendCodeButton,
            &QPushButton::clicked,
            this,
            [this]() { onSendResetCodeClicked(); }
        );
    }

    if (refs.resetSubmitButton) {
        QObject::connect(
            refs.resetSubmitButton,
            &QPushButton::clicked,
            this,
            [this]() { onResetPasswordClicked(); }
        );
    }

    if (refs.resetCancelButton) {
        QObject::connect(
            refs.resetCancelButton,
            &QPushButton::clicked,
            this,
            [this]() { onResetPasswordCancelled(); }
        );
    }

    if (refs.resetPasswordDialog) {
        QObject::connect(
            refs.resetPasswordDialog,
            &QDialog::rejected,
            this,
            [this]() { onResetPasswordCancelled(); }
        );
    }

    // 已保存账号：选择后填充表单，删除按钮清除本地记忆。
    if (refs.savedAccountCombo) {
        QObject::connect(
            refs.savedAccountCombo,
            QOverload<int>::of(&QComboBox::currentIndexChanged),
            this,
            [this](int index) { onSavedAccountSelected(index); }
        );
    }

    if (refs.deleteSavedAccountButton) {
        QObject::connect(
            refs.deleteSavedAccountButton,
            &QPushButton::clicked,
            this,
            [this]() { onDeleteSavedAccountClicked(); }
        );
    }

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
        refs.workOrderButton,
        &QPushButton::clicked,
        this,
        [this]() { onWorkOrderClicked(); }
    );

    if (refs.mailboxButton) {
        QObject::connect(
            refs.mailboxButton,
            &QPushButton::clicked,
            this,
            [this]() { onMailboxClicked(); }
        );
    }

    QObject::connect(
        refs.dingtalkLoginButton,
        &QPushButton::clicked,
        this,
        [this]() { onDingTalkLoginClicked(); }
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

    // 历史条目右侧“...”菜单：删除 / 导出。
    if (auto *conversationList =
            qobject_cast<ConversationListWidget *>(
                refs.conversationList
            )) {

        QObject::connect(
            conversationList,
            &ConversationListWidget::deleteRequested,
            this,
            [this](const QString &conversationId) {
                onDeleteConversationRequested(conversationId);
            }
        );

        QObject::connect(
            conversationList,
            &ConversationListWidget::exportRequested,
            this,
            [this](
                const QString &conversationId,
                const QString &format
            ) {
                onExportConversationRequested(
                    conversationId,
                    format
                );
            }
        );
    }

    // “+”按钮挂“传图 / 文档文件”菜单（按文件类型分开）。
    if (refs.attachButton) {
        auto *menu = new QMenu(refs.attachButton);

        auto *imageAction = menu->addAction("传图");
        auto *allDocsAction = menu->addAction("全部支持的文档");
        auto *pdfAction = menu->addAction("PDF 文件");
        auto *txtAction = menu->addAction("TXT 文本");
        auto *csvAction = menu->addAction("CSV 表格 (csv)");
        auto *docxAction = menu->addAction("Word 文档 (docx)");
        auto *pptxAction = menu->addAction("PPT 演示文稿 (pptx)");
        auto *xlsxAction = menu->addAction("Excel 表格 (xlsx)");
        auto *xlsAction = menu->addAction("Excel 97-2003 (xls)");

        QObject::connect(
            imageAction,
            &QAction::triggered,
            this,
            [this]() { onPickImages(); }
        );

        QObject::connect(
            allDocsAction,
            &QAction::triggered,
            this,
            [this]() {
                onPickDocument(
                    "选择文档（可多选）",
                    "所有支持的文档 (*.pdf *.txt *.csv *.docx "
                    "*.pptx *.xlsx *.xls)"
                );
            }
        );

        QObject::connect(
            pdfAction,
            &QAction::triggered,
            this,
            [this]() {
                onPickDocument(
                    "选择 PDF 文件",
                    "PDF 文件 (*.pdf)"
                );
            }
        );

        QObject::connect(
            txtAction,
            &QAction::triggered,
            this,
            [this]() {
                onPickDocument(
                    "选择 TXT 文本文件",
                    "TXT 文本 (*.txt)"
                );
            }
        );

        QObject::connect(
            csvAction,
            &QAction::triggered,
            this,
            [this]() {
                onPickDocument(
                    "选择 CSV 表格",
                    "CSV 文件 (*.csv)"
                );
            }
        );

        QObject::connect(
            docxAction,
            &QAction::triggered,
            this,
            [this]() {
                onPickDocument(
                    "选择 Word 文档",
                    "Word 文档 (*.docx)"
                );
            }
        );

        QObject::connect(
            pptxAction,
            &QAction::triggered,
            this,
            [this]() {
                onPickDocument(
                    "选择 PPT 演示文稿",
                    "PPT 演示文稿 (*.pptx)"
                );
            }
        );

        QObject::connect(
            xlsxAction,
            &QAction::triggered,
            this,
            [this]() {
                onPickDocument(
                    "选择 Excel 表格",
                    "Excel 表格 (*.xlsx)"
                );
            }
        );

        QObject::connect(
            xlsAction,
            &QAction::triggered,
            this,
            [this]() {
                onPickDocument(
                    "选择 Excel 97-2003 表格",
                    "Excel 97-2003 (*.xls)"
                );
            }
        );

        refs.attachButton->setMenu(menu);
    }

    if (refs.uploadCancelButton) {
        QObject::connect(
            refs.uploadCancelButton,
            &QPushButton::clicked,
            this,
            [this]() { cancelFileUpload(); }
        );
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

    // UI-only：主题菜单项。只影响客户端绘制，不涉及协议。
    if (refs.themeNightAction) {
        QObject::connect(
            refs.themeNightAction,
            &QAction::triggered,
            this,
            [this]() { applyAppTheme(AppTheme::Night); }
        );
    }

    if (refs.themeDayAction) {
        QObject::connect(
            refs.themeDayAction,
            &QAction::triggered,
            this,
            [this]() { applyAppTheme(AppTheme::Day); }
        );
    }

    // 读取本地账号簿，选中上次使用的账号并填充登录表单。
    refreshSavedAccounts();
    applySavedAccountToLoginForm(selectedSavedAccountId());
}


// ============================================================
//  三、输入事件过滤
// ============================================================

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

    // 记录输入法预编辑状态，避免中文选词时回车误发送；
    // 预编辑期间字符还没写入 QTextDocument，Qt 仍会绘制 placeholder
    // 并与预编辑文字重叠，这里临时清空，预编辑结束再恢复。
    if (event->type() == QEvent::InputMethod) {
        if (!isMessageInput) {
            return QObject::eventFilter(watched, event);
        }

        auto *inputMethodEvent =
            static_cast<QInputMethodEvent *>(event);

        m_imeComposing =
            !inputMethodEvent->preeditString().isEmpty();

        if (m_ui.messageInput) {
            if (m_imeComposing) {
                if (!m_placeholderHiddenForIme &&
                    !m_ui.messageInput->placeholderText().isEmpty()) {

                    m_placeholderBackup =
                        m_ui.messageInput->placeholderText();
                    m_placeholderHiddenForIme = true;
                    m_ui.messageInput->setPlaceholderText(
                        QString()
                    );
                }
            } else if (m_placeholderHiddenForIme) {
                m_placeholderHiddenForIme = false;

                if (m_ui.messageInput->placeholderText().isEmpty()) {
                    m_ui.messageInput->setPlaceholderText(
                        m_placeholderBackup
                    );
                }
            }
        }

        return QObject::eventFilter(watched, event);
    }

    // 预编辑过程中焦点离开时，也恢复 placeholder，
    // 避免提示文字一直处于被清空的状态。
    if (event->type() == QEvent::FocusOut &&
        (isMessageInput || isMessageViewport)) {

        m_imeComposing = false;

        if (m_placeholderHiddenForIme && m_ui.messageInput) {
            m_placeholderHiddenForIme = false;

            if (m_ui.messageInput->placeholderText().isEmpty()) {
                m_ui.messageInput->setPlaceholderText(
                    m_placeholderBackup
                );
            }
        }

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
            collectDroppedFiles(mime);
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
            collectDroppedFiles(mime);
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


// ============================================================
//  四、图片附件入口
// ============================================================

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
        m_images.addFile(path);
    }
}


void BackendController::onPickDocument(
    const QString &title,
    const QString &filter
)
{
    const QStringList paths = QFileDialog::getOpenFileNames(
        m_ui.messageInput,
        title,
        QString(),
        filter
    );

    for (const QString &path : paths) {
        if (!path.isEmpty()) {
            m_files.addFile(path);
        }
    }
}


void BackendController::collectDroppedFiles(const QMimeData *mime)
{
    if (!mime) {
        return;
    }

    if (m_state.uploadBusy) {
        appendChatNotice(
            m_ui,
            m_state,
            "正在上传文件，请稍后再添加附件",
            themeColors(currentTheme()).textMuted
        );
        return;
    }

    if (mime->hasImage()) {
        m_images.addFromMime(mime);
    }

    if (!mime->hasUrls()) {
        return;
    }

    static const QStringList imageSuffixes = {
        "png", "jpg", "jpeg", "webp", "bmp", "gif",
    };

    static const QStringList documentSuffixes = {
        "pdf", "txt", "csv", "docx", "pptx", "xlsx", "xls",
    };

    for (const QUrl &url : mime->urls()) {
        if (!url.isLocalFile()) {
            continue;
        }

        const QFileInfo info(url.toLocalFile());

        if (!info.exists() || !info.isFile()) {
            appendChatNotice(
                m_ui,
                m_state,
                "仅支持拖入文件，暂不支持文件夹",
                themeColors(currentTheme()).error
            );
            continue;
        }

        const QString suffix = info.suffix().toLower();

        if (documentSuffixes.contains(suffix)) {
            m_files.addFile(info.absoluteFilePath());
        } else if (imageSuffixes.contains(suffix)) {
            m_images.addFile(info.absoluteFilePath());
        } else {
            appendChatNotice(
                m_ui,
                m_state,
                "暂不支持该文件类型：" + info.fileName(),
                themeColors(currentTheme()).error
            );
        }
    }
}


void BackendController::disconnectFromHost()
{
    m_transport.disconnectFromHost();
}


// ============================================================
//  五、模型会话动作
// ============================================================

void BackendController::onLoadKeyClicked()
{
    const QString startDir = m_lastKeyDir.isEmpty()
        ? QDir::homePath()
        : m_lastKeyDir;

    const QString path = QFileDialog::getOpenFileName(
        m_ui.skKeyInput ? m_ui.skKeyInput->window() : nullptr,
        "选择 sk-key 文件",
        startDir,
        "文本文件 (*.txt);;所有文件 (*)"
    );

    if (path.isEmpty()) {
        return;
    }

    m_lastKeyDir = QFileInfo(path).absolutePath();

    QString key;
    QString error;

    if (!loadSkKeyFromFile(path, &key, &error)) {
        QMessageBox::warning(
            m_ui.skKeyInput ? m_ui.skKeyInput->window() : nullptr,
            "加载 sk-key 失败",
            error
        );
        return;
    }

    m_ui.skKeyInput->setText(key);
    m_ui.skKeyInput->setCursorPosition(key.size());
    m_ui.skKeyInput->setFocus();

    // 输入框是密码回显，用 tooltip 让用户确认已加载哪个文件。
    m_ui.skKeyInput->setToolTip(
        QString("已从文件加载：%1").arg(QFileInfo(path).fileName())
    );
}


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

    if (!m_transport.isConnected()) {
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

    // 历史列表/加载尚未完成时不允许连接，避免界面会话和
    // 模型会话指向不同的对话。
    if (m_state.historyBusy) {
        appendChatNotice(
            m_ui,
            m_state,
            "正在加载历史对话，请稍候再连接",
            themeColors(currentTheme()).textMuted
        );
        return;
    }

    // 钉钉默认身份：留空表示清除账号保存值，改用引擎默认。
    const QString dingtalkUserId =
        m_ui.dingtalkUserIdInput
            ? m_ui.dingtalkUserIdInput->text().trimmed()
            : QString();

    const QString deptText =
        m_ui.dingtalkDeptIdInput
            ? m_ui.dingtalkDeptIdInput->text().trimmed()
            : QString();

    int dingtalkDeptId = 0;

    if (!deptText.isEmpty()) {
        bool ok = false;
        dingtalkDeptId = deptText.toInt(&ok);

        if (!ok || dingtalkDeptId < 0) {
            QMessageBox::warning(
                m_ui.connectionDialog,
                QStringLiteral("连接设置"),
                QStringLiteral("部门 ID 必须是非负整数")
            );

            if (m_ui.dingtalkDeptIdInput) {
                m_ui.dingtalkDeptIdInput->setFocus();
            }

            return;
        }
    }

    // 未连接时浏览过的历史对话：连接后继续它。
    // 只续接列表中真实存在的会话；新建但尚未落盘的空对话
    // 不传 conversation_id，让引擎创建新会话。
    QString continueConversationId = m_state.currentConversationId;

    if (!continueConversationId.isEmpty() &&
        !findConversationItem(
            m_ui.conversationList,
            continueConversationId
        )) {

        continueConversationId.clear();
    }

    m_connectConversationId = continueConversationId;

    // 重置模型连接状态，但保留历史列表和当前查看的对话。
    setBackendUiDisconnected(m_ui, m_state, true);

    // 连接过程中暂时锁住历史操作，避免界面会话与模型会话错位。
    m_state.historyBusy = true;
    setHistoryControlsEnabled(m_ui, m_state);

    if (continueConversationId.isEmpty()) {
        m_ui.chatView->clear();
        m_state.displayMessages = QJsonArray();
    }

    m_ui.currentConversationLabel->setText("当前：连接中");

    m_state.skKey = skKey;
    m_socketFailureNotified = false;

    m_ui.connectButton->setEnabled(false);
    m_ui.disconnectButton->setEnabled(false);
    m_ui.sendButton->setEnabled(false);
    m_ui.userIdLabel->setText("连接中");

    sendRequest(
        makeConnectRequest(
            skKey,
            continueConversationId,
            dingtalkUserId,
            dingtalkDeptId
        )
    );

    fprintf(stdout, "[Harness] Connecting model session...\n");

    fflush(stdout);
}


// ============================================================
//  六、登录 / 注册动作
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

    // 暂存本次凭据；只有服务端返回 logged_in 后才写入本地账号簿。
    m_pendingCredential.identifier = account;
    m_pendingCredential.password = password;
    m_pendingCredential.rememberPassword =
        !m_ui.rememberPasswordCheck
        || m_ui.rememberPasswordCheck->isChecked();
    m_pendingCredential.valid = true;

    sendAuthRequest(makeLoginRequest(account, password));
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

    // 注册成功即自动登录；按“记住密码”复选框状态保存凭据。
    m_pendingCredential.identifier = email;
    m_pendingCredential.password = password;
    m_pendingCredential.rememberPassword =
        !m_ui.rememberPasswordCheck
        || m_ui.rememberPasswordCheck->isChecked();
    m_pendingCredential.valid = true;

    sendAuthRequest(
        makeRegisterRequest(email, code, username, password)
    );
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

    sendAuthRequest(makeSendCodeRequest(email));
}


void BackendController::onForgotPasswordClicked()
{
    if (m_state.loggedIn ||
        m_state.authBusy ||
        m_state.resetBusy ||
        !m_ui.resetPasswordDialog) {

        return;
    }

    if (m_ui.resetEmailInput) {
        m_ui.resetEmailInput->clear();

        // 登录框里已经填了邮箱时直接带入，减少重复输入。
        if (m_ui.loginAccountInput &&
            m_ui.loginAccountInput->text().contains(
                QStringLiteral("@")
            )) {

            m_ui.resetEmailInput->setText(
                m_ui.loginAccountInput->text().trimmed()
            );
        }
    }

    if (m_ui.resetCodeInput) {
        m_ui.resetCodeInput->clear();
    }

    if (m_ui.resetNewPasswordInput) {
        m_ui.resetNewPasswordInput->clear();
    }

    if (m_ui.resetConfirmPasswordInput) {
        m_ui.resetConfirmPasswordInput->clear();
    }

    if (m_ui.resetStatusLabel) {
        m_ui.resetStatusLabel->clear();
    }

    setResetControlsEnabled(m_ui, m_state);

    m_ui.resetPasswordDialog->show();
    m_ui.resetPasswordDialog->raise();
    m_ui.resetPasswordDialog->activateWindow();

    if (m_ui.resetEmailInput) {
        m_ui.resetEmailInput->setFocus();
        m_ui.resetEmailInput->setCursorPosition(
            m_ui.resetEmailInput->text().size()
        );
    }
}


void BackendController::onSendResetCodeClicked()
{
    if (m_state.resetBusy) {
        return;
    }

    const QString email = m_ui.resetEmailInput
        ? m_ui.resetEmailInput->text().trimmed()
        : QString();

    if (email.isEmpty()) {
        if (m_ui.resetStatusLabel) {
            m_ui.resetStatusLabel->setText("请先填写注册邮箱");
        }

        if (m_ui.resetEmailInput) {
            m_ui.resetEmailInput->setFocus();
        }
        return;
    }

    if (m_ui.resetStatusLabel) {
        m_ui.resetStatusLabel->setText("正在发送验证码...");
    }

    sendResetRequest(makeSendResetCodeRequest(email));
}


void BackendController::onResetPasswordClicked()
{
    if (m_state.resetBusy) {
        return;
    }

    const QString email = m_ui.resetEmailInput
        ? m_ui.resetEmailInput->text().trimmed()
        : QString();
    const QString code = m_ui.resetCodeInput
        ? m_ui.resetCodeInput->text().trimmed()
        : QString();
    const QString newPassword = m_ui.resetNewPasswordInput
        ? m_ui.resetNewPasswordInput->text()
        : QString();
    const QString confirmPassword = m_ui.resetConfirmPasswordInput
        ? m_ui.resetConfirmPasswordInput->text()
        : QString();

    if (email.isEmpty()) {
        if (m_ui.resetStatusLabel) {
            m_ui.resetStatusLabel->setText("请先填写注册邮箱");
        }

        if (m_ui.resetEmailInput) {
            m_ui.resetEmailInput->setFocus();
        }
        return;
    }

    if (code.isEmpty()) {
        if (m_ui.resetStatusLabel) {
            m_ui.resetStatusLabel->setText("请输入邮箱验证码");
        }

        if (m_ui.resetCodeInput) {
            m_ui.resetCodeInput->setFocus();
        }
        return;
    }

    if (newPassword.size() < 8 || newPassword.size() > 128) {
        if (m_ui.resetStatusLabel) {
            m_ui.resetStatusLabel->setText(
                "新密码长度需为 8~128 个字符"
            );
        }

        if (m_ui.resetNewPasswordInput) {
            m_ui.resetNewPasswordInput->setFocus();
        }
        return;
    }

    if (newPassword != confirmPassword) {
        if (m_ui.resetStatusLabel) {
            m_ui.resetStatusLabel->setText(
                "两次输入的新密码不一致"
            );
        }

        if (m_ui.resetConfirmPasswordInput) {
            m_ui.resetConfirmPasswordInput->setFocus();
        }
        return;
    }

    if (m_ui.resetStatusLabel) {
        m_ui.resetStatusLabel->setText("正在重置密码...");
    }

    sendResetRequest(
        makeResetPasswordRequest(email, code, newPassword)
    );
}


void BackendController::sendResetRequest(const QJsonObject &request)
{
    m_state.resetBusy = true;
    setResetControlsEnabled(m_ui, m_state);

    if (m_transport.isConnected()) {
        sendRequest(request);
        return;
    }

    // 未连接：暂存请求，建连成功后由 onTransportConnected 补发。
    m_pendingResetRequest = request;
    m_socketFailureNotified = false;

    if (m_ui.resetStatusLabel) {
        m_ui.resetStatusLabel->setText("正在连接服务器...");
    }

    if (m_transport.socketState() == QAbstractSocket::UnconnectedState) {
        m_transport.connectToHost();
    }
}


void BackendController::onResetPasswordCancelled()
{
    if (m_state.resetBusy) {
        return;
    }

    if (m_ui.resetPasswordDialog) {
        m_ui.resetPasswordDialog->hide();
    }

    if (m_ui.resetEmailInput) {
        m_ui.resetEmailInput->clear();
    }

    if (m_ui.resetCodeInput) {
        m_ui.resetCodeInput->clear();
    }

    if (m_ui.resetNewPasswordInput) {
        m_ui.resetNewPasswordInput->clear();
    }

    if (m_ui.resetConfirmPasswordInput) {
        m_ui.resetConfirmPasswordInput->clear();
    }

    if (m_ui.resetStatusLabel) {
        m_ui.resetStatusLabel->clear();
    }
}


void BackendController::sendAuthRequest(
    const QJsonObject &request
)
{
    m_state.authBusy = true;
    setAuthControlsEnabled(m_ui, m_state);

    if (m_transport.isConnected()) {
        setAuthStatus(m_ui, "正在处理...");
        sendRequest(request);
        return;
    }

    // 未连接：暂存请求，建连成功后由 onTransportConnected 补发。
    m_pendingAuthRequest = request;
    m_socketFailureNotified = false;

    setAuthStatus(m_ui, "正在连接后端...");

    if (m_transport.socketState() == QAbstractSocket::UnconnectedState) {
        m_transport.connectToHost();
    }
}


// ============================================================
//  七、个人信息动作
// ============================================================

void BackendController::onProfileClicked()
{
    if (!m_state.loggedIn ||
        m_state.assistantActive ||
        m_state.accountBusy ||
        m_state.uploadBusy) {

        return;
    }

    if (!m_transport.isConnected()) {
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
        m_state.accountBusy ||
        m_state.uploadBusy) {

        return;
    }

    if (!m_transport.isConnected()) {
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

    m_images.clear();
    m_files.clear();

    m_state.accountBusy = true;
    setAccountControlsEnabled(m_ui, m_state);

    sendRequest(makeLogoutRequest());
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

    sendRequest(makeUpdateProfileRequest(username));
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

    // 密码修改成功后，如果本地账号簿保存过密码，同步新密文。
    m_pendingNewPassword = newPassword;
    m_hasPendingNewPassword = true;

    m_state.accountBusy = true;
    setAccountControlsEnabled(m_ui, m_state);

    if (m_ui.profileStatusLabel) {
        m_ui.profileStatusLabel->setText("正在修改密码...");
    }

    sendRequest(
        makeChangePasswordRequest(oldPassword, newPassword)
    );
}


void BackendController::onCloseProfileClicked()
{
    if (m_ui.profileDialog) {
        m_ui.profileDialog->hide();
    }
}


// ============================================================
//  八、发送消息
// ============================================================

void BackendController::onSendClicked()
{
    // 回答流式生成中、历史会话加载中或文件上传中，忽略本次发送
    if (m_state.assistantActive ||
        m_state.historyBusy ||
        m_state.uploadBusy) {

        return;
    }

    const QString message =
        m_ui.messageInput->toPlainText().trimmed();
    const bool hasImages = !m_images.isEmpty();
    const bool hasFile = !m_files.isEmpty();

    if (message.isEmpty() && !hasImages && !hasFile) {
        m_ui.messageInput->setFocus();
        return;
    }

    if (!m_state.connected ||
        !m_transport.isConnected()) {

        appendChatNotice(
            m_ui,
            m_state,
            "尚未连接后端，请先连接",
            themeColors(currentTheme()).textMuted
        );

        return;
    }

    // 文件（以及图文混合）：先把全部文件按队列逐个上传，
    // 全部完成后再统一发送 chat / multimodal_hybrid。
    if (hasFile) {
        const QList<PendingFile> files = m_files.allFiles();

        if (files.isEmpty()) {
            m_ui.messageInput->setFocus();
            return;
        }

        m_pendingChatText = message;

        if (m_pendingChatText.isEmpty()) {
            m_pendingChatText = hasImages
                ? QStringLiteral("请读取并理解以上文件和图片")
                : QStringLiteral("请读取并理解以上文件");
        }

        m_pendingChatImages =
            hasImages ? m_images.toJson() : QJsonArray();
        m_pendingImageCount =
            hasImages ? m_images.count() : 0;

        m_uploadQueue = files;
        m_uploadBatchTotal = files.size();
        m_uploadBatchIndex = 0;

        m_files.setLocked(true);
        setUploadBusy(true);
        startNextFileUpload();
        return;
    }

    // UI-only：记录已发送的用户消息，供主题切换时本地重绘。
    // 不参与协议，也不写入服务端历史（历史仍由引擎负责）。
    const auto rememberUserMessage = [this](const QString &text) {
        QJsonObject record;
        record.insert("role", "user");
        record.insert("content", text);
        m_state.displayMessages.append(record);
    };

    // 有图片：走 multimodal_hybrid
    if (hasImages) {
        const QJsonArray images = m_images.toJson();

        const QString displayText = message.isEmpty()
            ? QString("（图片 %1 张）").arg(m_images.count())
            : message;

        sendRequest(
            makeMultimodalHybridRequest(
                m_state.userId,
                m_state.skKey,
                message,
                images
            )
        );

        appendChatUserMessage(
            m_ui,
            m_state,
            displayText
        );

        rememberUserMessage(displayText);

        m_ui.messageInput->clear();
        m_ui.messageInput->setFocus();
        m_images.clear();
        m_ui.sendButton->setEnabled(false);
        return;
    }

    // 无图片：正常 chat
    sendRequest(
        makeChatRequest(
            m_state.userId,
            m_state.skKey,
            message
        )
    );

    appendChatUserMessage(m_ui, m_state, message);

    rememberUserMessage(message);

    m_ui.messageInput->clear();
    m_ui.messageInput->setFocus();
    m_ui.sendButton->setEnabled(false);
}


void BackendController::onDisconnectClicked()
{
    if (!m_state.connected || m_state.uploadBusy) {
        return;
    }

    sendRequest(
        makeDisconnectRequest(m_state.userId, m_state.skKey)
    );

    m_ui.disconnectButton->setEnabled(false);
    m_ui.sendButton->setEnabled(false);
}


// ============================================================
//  九、历史会话动作
// ============================================================

bool BackendController::canStartHistoryRequest() const
{
    // 历史浏览只依赖账号登录，不依赖 sk-key / 模型会话。
    return m_state.loggedIn &&
           m_transport.isConnected() &&
           !m_state.assistantActive &&
           !m_state.historyBusy &&
           !m_state.uploadBusy;
}


bool BackendController::canStartSessionHistoryRequest() const
{
    return canStartHistoryRequest() && m_state.connected;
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

    if (!m_state.connected) {
        // 未连接模型：本地新建空对话，连接后再由引擎创建。
        m_state.currentConversationId.clear();
        m_state.currentConversationTitle = "新对话";
        m_state.displayMessages = QJsonArray();

        if (m_ui.chatView) {
            m_ui.chatView->clear();
        }

        if (m_ui.conversationList) {
            m_ui.conversationList->clearSelection();
            m_ui.conversationList->setCurrentItem(nullptr);
        }

        setCurrentConversationLabel(m_ui, m_state);

        appendChatNotice(
            m_ui,
            m_state,
            "已新建对话；输入 sk-key 连接后可开始聊天",
            themeColors(currentTheme()).textMuted
        );
        return;
    }

    beginHistoryRequest(
        makeHistoryNewRequest(m_state.userId, m_state.skKey)
    );
}


void BackendController::onRefreshHistoryClicked()
{
    if (!canStartHistoryRequest()) {
        return;
    }

    beginHistoryRequest(makeHistoryListRequest());
}


void BackendController::onSaveConversationClicked()
{
    if (!canStartSessionHistoryRequest()) {
        return;
    }

    beginHistoryRequest(
        makeHistorySaveRequest(m_state.userId, m_state.skKey)
    );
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

    beginHistoryRequest(
        makeHistoryLoadRequest(conversationId)
    );
}


void BackendController::onDeleteConversationRequested(
    const QString &conversationId
)
{
    if (conversationId.isEmpty() ||
        !canStartHistoryRequest()) {

        return;
    }

    QString title = conversationId;
    QListWidgetItem *item = findConversationItem(
        m_ui.conversationList,
        conversationId
    );

    if (item) {
        title = item->text();
    }

    const auto answer = QMessageBox::question(
        m_ui.chatView,
        "删除对话",
        QString(
            "确定删除对话「%1」吗？\n\n"
            "该对话的完整数据会从服务器删除，且无法恢复。"
        ).arg(title)
    );

    if (answer != QMessageBox::Yes) {
        return;
    }

    beginHistoryRequest(
        makeHistoryDeleteRequest(conversationId)
    );
}


void BackendController::onExportConversationRequested(
    const QString &conversationId,
    const QString &format
)
{
    if (conversationId.isEmpty() ||
        !canStartHistoryRequest()) {

        return;
    }

    HistoryExportFormat exportFormat =
        HistoryExportFormat::Markdown;

    if (format == "md") {
        exportFormat = HistoryExportFormat::Markdown;
    } else if (format == "json") {
        exportFormat = HistoryExportFormat::Json;
    } else {
        return;
    }

    QString title = conversationId;
    QListWidgetItem *item = findConversationItem(
        m_ui.conversationList,
        conversationId
    );

    if (item) {
        title = item->text();
    }

    const QString extension =
        exportFormat == HistoryExportFormat::Json
            ? QStringLiteral("json")
            : QStringLiteral("md");

    const QString filter =
        exportFormat == HistoryExportFormat::Json
            ? QStringLiteral("JSON 文件 (*.json)")
            : QStringLiteral("Markdown 文件 (*.md)");

    const QString safeName = sanitizeHistoryFileName(title);
    const QString suffix = QStringLiteral(".") + extension;

    const QString defaultPath = QDir::homePath()
        + QStringLiteral("/") + safeName + suffix;

    const QString filePath = QFileDialog::getSaveFileName(
        m_ui.chatView,
        "导出对话",
        defaultPath,
        filter
    );

    if (filePath.isEmpty()) {
        return;
    }

    QString path = filePath;

    if (!path.endsWith(suffix, Qt::CaseInsensitive)) {
        path += suffix;
    }

    m_pendingExport.conversationId = conversationId;
    m_pendingExport.format = format;
    m_pendingExport.filePath = path;
    m_pendingExport.valid = true;

    beginHistoryRequest(
        makeHistoryExportRequest(conversationId)
    );
}


void BackendController::onHistoryExported(
    const QJsonObject &event
)
{
    if (!m_pendingExport.valid) {
        m_state.historyBusy = false;
        setHistoryControlsEnabled(m_ui, m_state);

        if (m_state.connected && !m_state.assistantActive
            && m_ui.sendButton) {
            m_ui.sendButton->setEnabled(true);
        }
        return;
    }

    const PendingExport pending = m_pendingExport;

    m_pendingExport = PendingExport();

    m_state.historyBusy = false;
    setHistoryControlsEnabled(m_ui, m_state);

    if (m_state.connected && !m_state.assistantActive
        && m_ui.sendButton) {
        m_ui.sendButton->setEnabled(true);
    }

    const QJsonObject conversation =
        event.value("conversation").toObject();

    if (conversation.isEmpty()) {
        appendChatNotice(
            m_ui,
            m_state,
            "导出失败：服务端未返回会话内容",
            themeColors(currentTheme()).error
        );
        return;
    }

    const QString exportedId =
        conversation.value("conversation_id").toString();

    if (!exportedId.isEmpty() &&
        exportedId != pending.conversationId) {

        appendChatNotice(
            m_ui,
            m_state,
            "导出失败：服务端返回的会话不匹配",
            themeColors(currentTheme()).error
        );
        return;
    }

    HistoryExportFormat exportFormat =
        HistoryExportFormat::Markdown;

    if (pending.format == "json") {
        exportFormat = HistoryExportFormat::Json;
    }

    QString error;

    if (!exportHistoryConversation(
            conversation,
            exportFormat,
            pending.filePath,
            &error
        )) {

        appendChatNotice(
            m_ui,
            m_state,
            "导出失败：" + error,
            themeColors(currentTheme()).error
        );
        return;
    }

    appendChatNotice(
        m_ui,
        m_state,
        "对话已导出：" + pending.filePath,
        themeColors(currentTheme()).accentHover
    );
}


void BackendController::requestHistoryAfterLogin()
{
    if (!m_state.loggedIn || !m_transport.isConnected()) {
        return;
    }

    m_autoLoadLatestHistory = true;

    beginHistoryRequest(makeHistoryListRequest());
}


void BackendController::maybeAutoLoadLatestConversation(
    const QJsonObject &event
)
{
    if (!m_autoLoadLatestHistory) {
        return;
    }

    m_autoLoadLatestHistory = false;

    if (m_state.connected) {
        return;
    }

    const QJsonArray conversations =
        event.value("conversations").toArray();

    if (conversations.isEmpty()) {
        return;
    }

    const QString conversationId = conversations
        .first()
        .toObject()
        .value("conversation_id")
        .toString();

    if (conversationId.isEmpty()) {
        return;
    }

    // 登录后自动打开最近更新的一条历史对话。
    beginHistoryRequest(
        makeHistoryLoadRequest(conversationId)
    );
}


// ============================================================
//  十、传输层事件
// ============================================================

void BackendController::onTransportConnected()
{
    m_socketFailureNotified = false;

    if (!m_pendingAuthRequest.isEmpty()) {
        const QJsonObject request = m_pendingAuthRequest;

        m_pendingAuthRequest = QJsonObject();

        sendRequest(request);
        return;
    }

    if (!m_pendingResetRequest.isEmpty()) {
        const QJsonObject request = m_pendingResetRequest;

        m_pendingResetRequest = QJsonObject();

        sendRequest(request);
        return;
    }

    if (!m_state.loggedIn) {
        m_state.authBusy = false;

        setAuthControlsEnabled(m_ui, m_state);
        setAuthStatus(m_ui, "已连接服务器，请登录或注册");
    }
}


void BackendController::onJsonLineReceived(
    const QByteArray &line
)
{
    QJsonParseError parseError;
    const QJsonDocument doc =
        QJsonDocument::fromJson(line, &parseError);

    if (parseError.error != QJsonParseError::NoError ||
        !doc.isObject()) {

        handleBackendEvent(line, m_ui, m_state);
        return;
    }

    const QJsonObject event = doc.object();
    const QString eventType =
        event.value("type").toString();

    if (eventType.startsWith("dingtalk_auth_")) {
        handleDingTalkAuthEvent(event);
        return;
    }

    if (eventType.startsWith("mailbox_")) {
        if (event.contains("unreadCount")) {
            updateMailboxBadge(event.value("unreadCount").toInt(0));
        }

        if (eventType == "mailbox_error"
            && event.value("need_dingtalk_login").toBool(false)) {
            updateMailboxBadge(0);
        }

        if (m_mailboxDialog != nullptr) {
            m_mailboxDialog->handleServerEvent(event);
        }
        return;
    }

    if (eventType.startsWith("work_order_")) {
        if (m_workOrderDialog != nullptr) {
            m_workOrderDialog->handleServerEvent(event);
        }
        return;
    }

    // tool_call_request / tool_confirm_request / history_exported
    // 需要 Controller 立即处理，其余事件统一交给事件处理器。
    if (eventType == "tool_call_request") {
        onToolCallRequest(event);
        return;
    }

    if (eventType == "tool_confirm_request") {
        onToolConfirmRequest(event);
        return;
    }

    if (eventType == "file_upload_ready" ||
        eventType == "file_upload_progress" ||
        eventType == "file_upload_done" ||
        eventType == "file_upload_error" ||
        eventType == "file_upload_cancelled") {

        handleFileUploadEvent(event);
        return;
    }

    if (eventType == "engine_status") {
        onEngineStatus(event);
        return;
    }

    if (eventType == "engine_tool_started") {
        onEngineToolStarted(event);
        return;
    }

    if (eventType == "engine_tool_progress") {
        onEngineToolProgress(event);
        return;
    }

    if (eventType == "engine_tool_finished") {
        onEngineToolFinished(event);
        return;
    }

    if (eventType == "history_exported") {
        onHistoryExported(event);
        return;
    }

    handleBackendEvent(line, m_ui, m_state);
    if (eventType == "logged_in" ||
        eventType == "registered" ||
        eventType == "connected") {
        requestDingTalkBinding();
        requestMailboxUnreadCount();
    } else if (eventType == "logged_out") {
        m_dingTalkBoundUserId.clear();
        m_dingTalkBoundName.clear();
        updateDingTalkBindingLabel();
        updateMailboxBadge(0);
        if (m_mailboxDialog != nullptr) {
            m_mailboxDialog->reset();
            m_mailboxDialog->hide();
        }
    } else {
        updateDingTalkBindingLabel();
    }

    // 事件处理完、BackendState 已更新后，再同步本地账号簿。
    if (eventType == "logged_in" ||
        eventType == "registered") {

        rememberCredentialAfterAuth(m_state.accountId);
        requestHistoryAfterLogin();

    } else if (eventType == "auth_error" ||
               eventType == "profile_error") {

        // 登录/注册/改密失败：丢弃待保存凭据，不覆盖旧记录。
        m_pendingCredential = PendingCredential();
        m_pendingNewPassword.clear();
        m_hasPendingNewPassword = false;

    } else if (eventType == "profile_updated") {
        syncSavedAccountAfterProfileChange();

    } else if (eventType == "password_changed") {
        syncSavedAccountAfterPasswordChange();

    } else if (eventType == "password_reset") {
        // 本地账号簿里如果还存着旧密码，先清掉，避免下次自动填充错误密码。
        const QString email = event.value("email").toString();

        if (!email.isEmpty()) {
            m_savedAccounts.clearPasswordByEmail(email);
        }

    } else if (eventType == "connected") {
        // 客户端请求继续某条历史对话，但服务端回落到新会话时，
        // 清空旧的历史渲染，避免界面和模型会话不一致。
        const QString serverConversationId =
            event.value("conversation_id").toString();

        if (!m_connectConversationId.isEmpty() &&
            serverConversationId != m_connectConversationId) {

            if (m_ui.chatView) {
                m_ui.chatView->clear();
            }

            m_state.displayMessages = QJsonArray();

            appendChatNotice(
                m_ui,
                m_state,
                "原对话不存在，已开始新对话",
                themeColors(currentTheme()).textMuted
            );
        }

        m_connectConversationId.clear();

    } else if (eventType == "connect_failed" ||
               eventType == "disconnected") {

        abortFileUpload("连接已断开", false);
        m_connectConversationId.clear();

    } else if (eventType == "history_list_result") {
        maybeAutoLoadLatestConversation(event);

    } else if (eventType == "history_error") {
        // 历史请求失败：取消待执行的导出并恢复控件。
        m_pendingExport = PendingExport();
        m_autoLoadLatestHistory = false;

    } else if (eventType == "error") {
        // 文件上传期间收到通用错误时，避免界面一直停在“上传中”。
        abortFileUpload("服务器返回错误", false);

    } else if (eventType == "approval_notification" ||
               eventType == "approval_notification_summary") {
        requestMailboxUnreadCount();
        if (m_mailboxDialog != nullptr && m_mailboxDialog->isVisible()) {
            m_mailboxDialog->requestRefresh();
        }

    } else if (eventType == "logged_out") {
        // 退出登录后保留账号记录，并回填上次使用的账号。
        abortFileUpload("连接已断开", false);
        m_pendingExport = PendingExport();
        m_autoLoadLatestHistory = false;
        m_connectConversationId.clear();

        refreshSavedAccounts();
        applySavedAccountToLoginForm(
            m_savedAccounts.lastUsedAccountId()
        );
    }
}


void BackendController::onWorkOrderClicked()
{
    if (!m_state.loggedIn) {
        return;
    }

    if (m_workOrderDialog == nullptr) {
        m_workOrderDialog = new WorkOrderDialog(
            m_ui.chatView != nullptr
                ? m_ui.chatView->window()
                : nullptr,
            [this](const QJsonObject &request) {
                sendRequest(request);
            }
        );
        m_workOrderDialog->setModal(false);
    }

    m_workOrderDialog->show();
    m_workOrderDialog->raise();
    m_workOrderDialog->activateWindow();
}


void BackendController::onMailboxClicked()
{
    if (!m_state.loggedIn) {
        return;
    }

    if (m_mailboxDialog == nullptr) {
        m_mailboxDialog = new MailboxDialog(
            m_ui.chatView != nullptr
                ? m_ui.chatView->window()
                : nullptr,
            [this](const QJsonObject &request) {
                sendRequest(request);
            }
        );
        m_mailboxDialog->setModal(false);
    }

    m_mailboxDialog->show();
    m_mailboxDialog->raise();
    m_mailboxDialog->activateWindow();
    m_mailboxDialog->requestRefresh();
}


void BackendController::requestMailboxUnreadCount()
{
    if (!m_state.loggedIn || !m_transport.isConnected()) {
        updateMailboxBadge(0);
        return;
    }

    sendRequest(makeMailboxUnreadCountRequest());
}


void BackendController::updateMailboxBadge(int count)
{
    if (count < 0) {
        count = 0;
    }

    m_state.mailboxUnreadCount = count;

    if (m_ui.mailboxButton) {
        m_ui.mailboxButton->setBadgeCount(count);
    }
}


void BackendController::updateDingTalkBindingLabel()
{
    if (m_ui.dingtalkBindingLabel == nullptr) {
        return;
    }
    if (m_dingTalkAuthPollTimer.isActive()) {
        return;
    }
    m_ui.dingtalkBindingLabel->setText(
        m_dingTalkBoundUserId.isEmpty()
            ? QStringLiteral("钉钉账号：未绑定")
            : (m_dingTalkBoundName.isEmpty()
                ? QStringLiteral("钉钉账号：已绑定 userId %1")
                    .arg(m_dingTalkBoundUserId)
                : QStringLiteral("钉钉账号：已绑定 %1（%2）")
                    .arg(m_dingTalkBoundName, m_dingTalkBoundUserId))
    );
}


void BackendController::requestDingTalkBinding()
{
    if (!m_state.loggedIn) {
        m_dingTalkBoundUserId.clear();
        m_dingTalkBoundName.clear();
        updateDingTalkBindingLabel();
        return;
    }
    QJsonObject request;
    request.insert("type", "dingtalk_auth_current");
    sendRequest(request);
}


void BackendController::onDingTalkLoginClicked()
{
    if (!m_state.loggedIn) {
        return;
    }

    m_dingTalkAuthPollTimer.stop();
    m_dingTalkAuthState.clear();
    if (m_ui.dingtalkBindingLabel) {
        m_ui.dingtalkBindingLabel->setText("钉钉账号：正在启动授权…");
    }
    QJsonObject request;
    request.insert("type", "dingtalk_auth_start");
    sendRequest(request);
}


void BackendController::pollDingTalkLoginStatus()
{
    if (m_dingTalkAuthState.isEmpty() || !m_state.loggedIn) {
        m_dingTalkAuthPollTimer.stop();
        return;
    }
    QJsonObject request;
    request.insert("type", "dingtalk_auth_status");
    request.insert("state", m_dingTalkAuthState);
    sendRequest(request);
}


void BackendController::handleDingTalkAuthEvent(const QJsonObject &event)
{
    const QString type = event.value("type").toString();

    if (type == "dingtalk_auth_started") {
        if (!event.value("success").toBool()) {
            m_dingTalkAuthPollTimer.stop();
            if (m_ui.dingtalkBindingLabel) {
                m_ui.dingtalkBindingLabel->setText(
                    "钉钉账号：" + event.value("message").toString()
                );
            }
            return;
        }
        m_dingTalkAuthState = event.value("state").toString();
        if (m_ui.dingtalkBindingLabel) {
            m_ui.dingtalkBindingLabel->setText("钉钉账号：等待钉钉授权…");
        }
        m_dingTalkAuthPollTimer.start();
        QDesktopServices::openUrl(QUrl(event.value("authUrl").toString()));
        return;
    }

    if (type == "dingtalk_auth_status_result") {
        const QString status = event.value("status").toString();
        if (status == "success") {
            m_dingTalkAuthPollTimer.stop();
            m_dingTalkAuthState.clear();
            const QString userId = event.value("dingtalkUserId").toString();
            const QString name = event.value("name").toString();
            m_dingTalkBoundUserId = userId;
            m_dingTalkBoundName = name;
            if (m_ui.dingtalkBindingLabel) {
                m_ui.dingtalkBindingLabel->setText(
                    name.isEmpty()
                        ? QString("钉钉账号：已绑定 userId %1").arg(userId)
                        : QString("钉钉账号：已绑定 %1（%2）").arg(name, userId)
                );
            }
            requestMailboxUnreadCount();
            if (m_mailboxDialog != nullptr && m_mailboxDialog->isVisible()) {
                m_mailboxDialog->requestRefresh();
            }
            return;
        }
        if (status == "pending" || status == "processing") {
            if (m_ui.dingtalkBindingLabel) {
                m_ui.dingtalkBindingLabel->setText("钉钉账号：等待钉钉授权…");
            }
            return;
        }
        m_dingTalkAuthPollTimer.stop();
        m_dingTalkAuthState.clear();
        if (m_ui.dingtalkBindingLabel) {
            m_ui.dingtalkBindingLabel->setText(
                "钉钉登录失败：" + event.value("message").toString()
            );
        }
        return;
    }

    if (type == "dingtalk_auth_error") {
        m_dingTalkAuthPollTimer.stop();
        m_dingTalkAuthState.clear();
        if (m_ui.dingtalkBindingLabel) {
            m_ui.dingtalkBindingLabel->setText(
                "钉钉登录失败：" + event.value("message").toString()
            );
        }
        return;
    }

    if (type == "dingtalk_auth_unbound") {
        m_dingTalkAuthPollTimer.stop();
        m_dingTalkAuthState.clear();
        m_dingTalkBoundUserId.clear();
        m_dingTalkBoundName.clear();
        if (m_ui.dingtalkUserIdInput) {
            m_ui.dingtalkUserIdInput->clear();
        }
        updateDingTalkBindingLabel();
        updateMailboxBadge(0);
        if (m_mailboxDialog != nullptr) {
            m_mailboxDialog->reset();
            if (m_mailboxDialog->isVisible()) {
                m_mailboxDialog->requestRefresh();
            }
        }
        return;
    }

    if (type == "dingtalk_auth_current_result") {
        if (event.value("bound").toBool()) {
            m_dingTalkBoundUserId =
                event.value("dingtalkUserId").toString();
            m_dingTalkBoundName = event.value("name").toString();
            requestMailboxUnreadCount();
        } else {
            m_dingTalkBoundUserId.clear();
            m_dingTalkBoundName.clear();
            updateMailboxBadge(0);
            if (m_mailboxDialog != nullptr) {
                m_mailboxDialog->reset();
                if (m_mailboxDialog->isVisible()) {
                    m_mailboxDialog->requestRefresh();
                }
            }
        }
        updateDingTalkBindingLabel();
    }
}


void BackendController::onTransportDisconnected()
{
    abortFileUpload("连接已断开", false);

    m_pendingAuthRequest = QJsonObject();
    m_pendingResetRequest = QJsonObject();
    m_pendingCredential = PendingCredential();
    m_pendingNewPassword.clear();
    m_hasPendingNewPassword = false;
    m_pendingExport = PendingExport();
    m_autoLoadLatestHistory = false;
    m_connectConversationId.clear();
    m_state.authBusy = false;

    m_images.clear();
    m_files.clear();

    updateMailboxBadge(0);
    if (m_mailboxDialog != nullptr) {
        m_mailboxDialog->reset();
        m_mailboxDialog->hide();
    }

    // errorOccurred 通常先于 disconnected 到达，
    // 这里避免重复弹“连接断开”提示。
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

    // setBackendUiUnauthenticated 会清空密码框，这里重新回填。
    refreshSavedAccounts();
    applySavedAccountToLoginForm(
        m_savedAccounts.lastUsedAccountId()
    );

    fprintf(stdout, "[Harness] Backend disconnected\n");

    fflush(stdout);
}


void BackendController::onTransportError(const QString &message)
{
    abortFileUpload("连接已断开", false);

    m_pendingAuthRequest = QJsonObject();
    m_pendingResetRequest = QJsonObject();
    m_pendingCredential = PendingCredential();
    m_pendingNewPassword.clear();
    m_hasPendingNewPassword = false;
    m_pendingExport = PendingExport();
    m_autoLoadLatestHistory = false;
    m_connectConversationId.clear();
    m_state.authBusy = false;
    m_socketFailureNotified = true;

    m_images.clear();
    m_files.clear();

    updateMailboxBadge(0);
    if (m_mailboxDialog != nullptr) {
        m_mailboxDialog->reset();
        m_mailboxDialog->hide();
    }

    setBackendUiUnauthenticated(m_ui, m_state);

    setAuthStatus(
        m_ui,
        QString("连接错误：%1").arg(message)
    );

    // setBackendUiUnauthenticated 会清空密码框，这里重新回填。
    refreshSavedAccounts();
    applySavedAccountToLoginForm(
        m_savedAccounts.lastUsedAccountId()
    );

    fprintf(
        stderr,
        "[Harness] Backend connection error: %s\n",
        message.toUtf8().constData()
    );

    fflush(stderr);
}


// ============================================================
//  十一、请求发送
// ============================================================

void BackendController::sendRequest(
    const QJsonObject &request
)
{
    // 真正的序列化与 socket 写入在传输层完成。
    m_transport.send(request);
}


// ============================================================
//  十二、主题切换（纯客户端 UI）
//
// 这里只改 QPalette/QSS 和聊天区重绘，
// 不发送请求、不修改事件处理、不影响连接/工具逻辑。
// ============================================================

void BackendController::applyAppTheme(AppTheme theme)
{
    // 流式输出或工具执行中不重绘，避免破坏当前渲染块位置。
    if (m_state.assistantActive ||
        m_state.historyBusy ||
        m_state.uploadBusy ||
        !m_state.activeToolCallId.isEmpty()) {

        appendChatNotice(
            m_ui,
            m_state,
            "正在生成、执行工具或传输文件，"
            "请结束后再切换主题",
            themeColors(currentTheme()).textMuted
        );
        return;
    }

    applyTheme(*qApp, theme);
    saveThemeSetting(theme);

    if (m_ui.themeNightAction) {
        m_ui.themeNightAction->setChecked(
            theme == AppTheme::Night
        );
    }

    if (m_ui.themeDayAction) {
        m_ui.themeDayAction->setChecked(
            theme == AppTheme::Day
        );
    }

    // 使用客户端保存的展示记录重绘聊天区，不访问网络。
    rerenderChatForTheme(m_ui, m_state);
}


// ============================================================
//  十三、客户端工具桥
// ============================================================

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
            themeColors(currentTheme()).error
        );
        return;
    }

    beginToolCallBlock(m_ui, m_state, callId, name, args);

    // 目前只有 run_windows_command 需要用户确认。
    if (name == "run_windows_command") {
        const QString cmd = args.value("command").toString();
        const QString description =
            event.value("description").toString().trimmed();

        QString mainText = description;

        if (mainText.isEmpty()) {
            mainText = QStringLiteral(
                "AI 助手需要在这台电脑上执行一个操作。"
                "它没有提供可读的操作说明，建议展开详情确认实际命令。"
            );
        }

        QMessageBox box(m_ui.chatView);

        box.setWindowTitle(QStringLiteral("确认本机操作"));
        box.setIcon(QMessageBox::Question);
        box.setTextFormat(Qt::PlainText);
        box.setText(mainText);
        box.setInformativeText(QStringLiteral(
            "该操作会在你的电脑上运行。说明由 AI 生成，"
            "实际执行的命令可以在“详情”中核对。"
        ));
        box.setDetailedText(cmd);
        box.setStandardButtons(
            QMessageBox::Yes | QMessageBox::No
        );
        box.setDefaultButton(QMessageBox::No);

        if (QAbstractButton *yesButton =
                box.button(QMessageBox::Yes)) {
            yesButton->setText(QStringLiteral("允许"));
        }

        if (QAbstractButton *noButton =
                box.button(QMessageBox::No)) {
            noButton->setText(QStringLiteral("拒绝"));
        }

        const int answer = box.exec();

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


void BackendController::onToolConfirmRequest(
    const QJsonObject &event
)
{
    const QString callId =
        event.value("call_id").toString().trimmed();

    if (callId.isEmpty()) {
        fprintf(
            stderr,
            "[Harness] Invalid tool_confirm_request: missing call_id\n"
        );
        fflush(stderr);
        return;
    }

    const QString toolName =
        event.value("name").toString();

    const QString title =
        event.value("title").toString(
            QStringLiteral("确认操作")
        );

    const QString text =
        event.value("text").toString();

    const QString details =
        event.value("details").toString();

    // 弹窗期间连接可能断开；先记下身份信息，
    // 确保回传时仍使用请求发生时的值。
    const int userId = m_state.userId;
    const QString skKey = m_state.skKey;

    QString message = text.isEmpty()
        ? QStringLiteral("是否确认执行该操作？")
        : text;

    if (!details.isEmpty()) {
        message += QStringLiteral("\n\n");
        message += details;
    }

    QMessageBox box(m_ui.chatView);

    box.setWindowTitle(title);
    box.setIcon(QMessageBox::Question);
    box.setTextFormat(Qt::PlainText);
    box.setText(message);
    box.setStandardButtons(
        QMessageBox::Yes | QMessageBox::No
    );
    box.setDefaultButton(QMessageBox::No);

    const bool isDingTalkSubmit =
        toolName == "dingtalk_submit_test_form_one";

    const bool isDingTalkApprovalAction =
        toolName == "dingtalk_execute_approval_task";

    if (QAbstractButton *yesButton =
            box.button(QMessageBox::Yes)) {
        if (isDingTalkSubmit) {
            yesButton->setText(
                QStringLiteral("确认提交")
            );
        } else if (isDingTalkApprovalAction) {
            yesButton->setText(
                QStringLiteral("确认执行")
            );
        } else {
            yesButton->setText(
                QStringLiteral("允许")
            );
        }
    }

    if (QAbstractButton *noButton =
            box.button(QMessageBox::No)) {
        noButton->setText(QStringLiteral("取消"));
    }

    const bool confirmed = (box.exec() == QMessageBox::Yes);

    sendRequest(
        makeToolConfirmResultRequest(
            userId,
            skKey,
            callId,
            confirmed
        )
    );
}


void BackendController::onEngineStatus(const QJsonObject &event)
{
    if (!m_ui.engineStatusLabel) {
        return;
    }

    const QString phase = event.value("phase").toString();
    const QString text = event.value("text").toString();

    if (phase == "idle" || text.isEmpty()) {
        m_ui.engineStatusLabel->clear();
        m_ui.engineStatusLabel->hide();
        return;
    }

    m_ui.engineStatusLabel->setText(text);
    m_ui.engineStatusLabel->show();
}


void BackendController::onEngineToolStarted(
    const QJsonObject &event
)
{
    const QString callId =
        event.value("call_id").toString().trimmed();

    if (callId.isEmpty()) {
        return;
    }

    const QString name = event.value("name").toString();

    QString displayName =
        event.value("display_name").toString();

    if (displayName.isEmpty()) {
        displayName = name;
    }

    const QString summary =
        event.value("summary").toString();

    QJsonObject args;
    args.insert("command", summary);

    beginToolCallBlock(
        m_ui,
        m_state,
        callId,
        displayName,
        args,
        true
    );
}


void BackendController::onEngineToolProgress(
    const QJsonObject &event
)
{
    const QString callId =
        event.value("call_id").toString().trimmed();

    const QString text = event.value("text").toString();

    if (callId.isEmpty() || text.isEmpty()) {
        return;
    }

    appendToolCallOutput(
        m_ui,
        m_state,
        callId,
        text,
        event.value("is_stderr").toBool(false)
    );
}


void BackendController::onEngineToolFinished(
    const QJsonObject &event
)
{
    const QString callId =
        event.value("call_id").toString().trimmed();

    if (callId.isEmpty()) {
        return;
    }

    const QString summary =
        event.value("summary").toString();

    const QString error = event.value("error").toString();

    if (!summary.isEmpty()) {
        appendToolCallOutput(
            m_ui,
            m_state,
            callId,
            summary,
            false
        );
    }

    if (!error.isEmpty()) {
        appendToolCallOutput(
            m_ui,
            m_state,
            callId,
            error,
            true
        );
    }

    const bool ok = event.value("ok").toBool(false);

    QJsonObject result;
    result.insert("ok", ok);
    result.insert("exit_code", ok ? 0 : -1);
    result.insert("timed_out", false);
    result.insert(
        "duration_ms",
        event.value("duration_ms").toDouble(0)
    );
    result.insert("stdout", QString());
    result.insert("stderr", QString());

    finishToolCallBlock(m_ui, m_state, callId, result);
}


void BackendController::onLocalToolFinished(
    const QString &callId,
    const QJsonObject &result
)
{
    finishToolCallBlock(m_ui, m_state, callId, result);

    sendRequest(
        makeToolCallResultRequest(
            m_state.userId,
            m_state.skKey,
            callId,
            result
        )
    );
}


// ============================================================
//  十四、本地账号记忆
//
// 账号信息与密码密文全部保存在客户端本地，不参与任何
// 请求/响应；协议与后端引擎完全不变。
// ============================================================

int BackendController::selectedSavedAccountId() const
{
    if (!m_ui.savedAccountCombo) {
        return 0;
    }

    return m_ui.savedAccountCombo->currentData().toInt();
}


void BackendController::refreshSavedAccounts()
{
    if (!m_ui.savedAccountCombo) {
        return;
    }

    const int previous = selectedSavedAccountId();
    const int lastUsed = m_savedAccounts.lastUsedAccountId();
    const QList<SavedAccount> accounts = m_savedAccounts.load();

    {
        // 重建列表期间屏蔽信号，避免逐项触发填充。
        const QSignalBlocker blocker(m_ui.savedAccountCombo);

        m_ui.savedAccountCombo->clear();
        m_ui.savedAccountCombo->addItem(
            "选择已保存账号",
            0
        );

        for (const SavedAccount &account : accounts) {
            QString label = account.username.trimmed();

            if (label.isEmpty()) {
                label = account.email.trimmed();
            } else if (!account.email.trimmed().isEmpty()) {
                label += QString(" (%1)")
                    .arg(account.email.trimmed());
            }

            if (label.isEmpty()) {
                label = QString("账号 %1").arg(account.accountId);
            }

            m_ui.savedAccountCombo->addItem(
                label,
                account.accountId
            );
        }

        const auto indexOfAccount = [this](int accountId) {
            if (accountId <= 0) {
                return 0;
            }

            for (
                int i = 1;
                i < m_ui.savedAccountCombo->count();
                ++i
            ) {
                if (
                    m_ui.savedAccountCombo
                        ->itemData(i)
                        .toInt() == accountId
                ) {
                    return i;
                }
            }

            return 0;
        };

        int targetIndex = indexOfAccount(previous);

        if (targetIndex == 0) {
            targetIndex = indexOfAccount(lastUsed);
        }

        m_ui.savedAccountCombo->setCurrentIndex(targetIndex);
    }

    if (m_ui.deleteSavedAccountButton) {
        m_ui.deleteSavedAccountButton->setEnabled(
            selectedSavedAccountId() > 0
            && !m_state.authBusy
            && !m_state.loggedIn
        );
    }
}


void BackendController::applySavedAccountToLoginForm(
    int accountId
)
{
    if (!m_ui.savedAccountCombo || accountId <= 0) {
        return;
    }

    int index = 0;

    for (
        int i = 1;
        i < m_ui.savedAccountCombo->count();
        ++i
    ) {
        if (
            m_ui.savedAccountCombo
                ->itemData(i)
                .toInt() == accountId
        ) {
            index = i;
            break;
        }
    }

    if (index <= 0) {
        return;
    }

    {
        const QSignalBlocker blocker(m_ui.savedAccountCombo);
        m_ui.savedAccountCombo->setCurrentIndex(index);
    }

    onSavedAccountSelected(index);
}


void BackendController::onSavedAccountSelected(int index)
{
    Q_UNUSED(index);

    if (!m_ui.savedAccountCombo) {
        return;
    }

    const int accountId = selectedSavedAccountId();

    if (m_ui.deleteSavedAccountButton) {
        m_ui.deleteSavedAccountButton->setEnabled(
            accountId > 0
            && !m_state.authBusy
            && !m_state.loggedIn
        );
    }

    if (accountId <= 0 || m_state.loggedIn || m_state.authBusy) {
        return;
    }

    const SavedAccount account =
        m_savedAccounts.find(accountId);

    if (account.accountId <= 0) {
        return;
    }

    QString identifier = account.loginIdentifier.trimmed();

    if (identifier.isEmpty()) {
        identifier = account.email.trimmed().isEmpty()
            ? account.username.trimmed()
            : account.email.trimmed();
    }

    if (m_ui.loginAccountInput) {
        m_ui.loginAccountInput->setText(identifier);
        m_ui.loginAccountInput->setCursorPosition(
            identifier.size()
        );
    }

    bool passwordOk = false;
    const QString password = account.hasPassword
        ? m_savedAccounts.passwordFor(accountId, &passwordOk)
        : QString();

    if (m_ui.loginPasswordInput) {
        m_ui.loginPasswordInput->setText(password);
    }

    if (account.hasPassword && m_ui.rememberPasswordCheck) {
        m_ui.rememberPasswordCheck->setChecked(true);
    }

    if (account.hasPassword && !passwordOk) {
        setAuthStatus(
            m_ui,
            "已保存的密码无法解密，请重新输入密码"
        );
    }

    if (m_ui.loginPasswordInput && password.isEmpty()) {
        m_ui.loginPasswordInput->setFocus();
    } else if (m_ui.loginButton) {
        m_ui.loginButton->setFocus();
    }
}


void BackendController::onDeleteSavedAccountClicked()
{
    const int accountId = selectedSavedAccountId();

    if (accountId <= 0 || m_state.loggedIn || m_state.authBusy) {
        return;
    }

    const SavedAccount account =
        m_savedAccounts.find(accountId);

    QString label = account.username.trimmed();

    if (label.isEmpty()) {
        label = account.email.trimmed();
    }

    if (label.isEmpty()) {
        label = QString("账号 %1").arg(accountId);
    }

    const auto answer = QMessageBox::question(
        m_ui.authPage,
        "删除已保存账号",
        QString(
            "确定删除账号「%1」的本地记忆吗？\n\n"
            "保存的密码也会一并清除。"
        ).arg(label)
    );

    if (answer != QMessageBox::Yes) {
        return;
    }

    m_savedAccounts.remove(accountId);
    refreshSavedAccounts();

    const int currentId = selectedSavedAccountId();

    if (currentId > 0) {
        // 删除的是较早的账号时，刷新逻辑会回退到上次使用的账号。
        applySavedAccountToLoginForm(currentId);
    } else {
        if (m_ui.loginAccountInput) {
            m_ui.loginAccountInput->clear();
        }

        if (m_ui.loginPasswordInput) {
            m_ui.loginPasswordInput->clear();
        }

        if (m_ui.rememberPasswordCheck) {
            m_ui.rememberPasswordCheck->setChecked(true);
        }
    }

    setAuthStatus(m_ui, "已删除本地账号记忆");
}


void BackendController::rememberCredentialAfterAuth(int accountId)
{
    if (accountId <= 0) {
        m_pendingCredential = PendingCredential();
        return;
    }

    const bool hadPending = m_pendingCredential.valid;

    QString identifier =
        m_pendingCredential.identifier.trimmed();
    const QString password = m_pendingCredential.password;

    if (identifier.isEmpty()) {
        identifier = m_state.accountEmail.trimmed().isEmpty()
            ? m_state.accountUsername.trimmed()
            : m_state.accountEmail.trimmed();
    }

    // 没有待保存凭据时（理论上不会发生），保留已有密码。
    const bool remember = hadPending
        ? m_pendingCredential.rememberPassword
        : true;

    m_savedAccounts.upsertFromLogin(
        accountId,
        m_state.accountUsername,
        m_state.accountEmail,
        identifier,
        password,
        remember
    );

    m_pendingCredential = PendingCredential();
    refreshSavedAccounts();
}


void BackendController::syncSavedAccountAfterProfileChange()
{
    if (m_state.accountId <= 0) {
        return;
    }

    m_savedAccounts.updateIdentity(
        m_state.accountId,
        m_state.accountUsername,
        m_state.accountEmail
    );

    refreshSavedAccounts();
}


void BackendController::syncSavedAccountAfterPasswordChange()
{
    if (m_hasPendingNewPassword
        && !m_pendingNewPassword.isEmpty()
        && m_state.accountId > 0) {

        m_savedAccounts.updatePassword(
            m_state.accountId,
            m_pendingNewPassword
        );
    }

    m_pendingNewPassword.clear();
    m_hasPendingNewPassword = false;

    refreshSavedAccounts();
}


// ============================================================
//  十五、文件上传
//
//  文件只做“客户端 -> 引擎”的接收落盘，不进入 chat /
//  multimodal_hybrid，也不会送给模型。
// ============================================================


qint64 BackendController::uploadTotalChunks() const
{
    if (m_upload.file.size <= 0 ||
        m_upload.chunkSize <= 0) {
        return 0;
    }

    return (m_upload.file.size + m_upload.chunkSize - 1)
        / m_upload.chunkSize;
}


bool BackendController::startSingleFileUpload(const PendingFile &file)
{
    if (!m_state.connected || !m_transport.isConnected()) {
        abortFileUpload("连接已断开", false);
        return false;
    }

    QFile probe(file.path);

    if (!probe.open(QIODevice::ReadOnly)) {
        abortFileUpload(
            "无法打开文件：" + probe.errorString(),
            false
        );
        return false;
    }

    const qint64 actualSize = probe.size();
    probe.close();

    if (actualSize <= 0) {
        abortFileUpload("文件为空，无法上传", false);
        return false;
    }

    resetUploadState();

    m_upload.uploadId =
        QStringLiteral("up_")
        + QUuid::createUuid().toString(QUuid::WithoutBraces);
    m_upload.file = file;
    m_upload.file.size = actualSize;
    m_upload.fileHandle.setFileName(file.path);

    if (!m_upload.fileHandle.open(QIODevice::ReadOnly)) {
        const QString error = m_upload.fileHandle.errorString();
        abortFileUpload("无法打开文件：" + error, false);
        return false;
    }

    m_upload.valid = true;
    m_upload.chunkSize = 0;
    m_upload.received = 0;
    m_upload.nextIndex = 0;
    m_upload.finishing = false;
    m_upload.hash.reset();

    if (m_ui.uploadProgressRow) {
        m_ui.uploadProgressRow->show();
    }

    if (m_ui.uploadFileNameLabel) {
        const QString displayName = m_uploadBatchTotal > 1
            ? QString("[%1/%2] %3")
                  .arg(m_uploadBatchIndex)
                  .arg(m_uploadBatchTotal)
                  .arg(file.name)
            : file.name;

        m_ui.uploadFileNameLabel->setToolTip(file.name);
        m_ui.uploadFileNameLabel->setText(
            m_ui.uploadFileNameLabel->fontMetrics().elidedText(
                displayName,
                Qt::ElideMiddle,
                420
            )
        );
    }

    if (m_ui.uploadProgressBar) {
        m_ui.uploadProgressBar->setRange(0, 0);
        m_ui.uploadProgressBar->setValue(0);
    }

    if (m_ui.uploadStatusLabel) {
        m_ui.uploadStatusLabel->setText("正在准备上传…");
    }

    if (m_ui.uploadCancelButton) {
        m_ui.uploadCancelButton->setEnabled(true);
    }

    m_uploadTimeoutTimer.start(kUploadResponseTimeoutMs);

    sendRequest(
        makeFileUploadBeginRequest(
            m_state.userId,
            m_state.skKey,
            m_upload.uploadId,
            m_state.currentConversationId,
            file.name,
            actualSize,
            file.mime
        )
    );

    appendChatNotice(
        m_ui,
        m_state,
        m_uploadBatchTotal > 1
            ? QString("开始上传文件（%1/%2）：%3（%4）")
                  .arg(m_uploadBatchIndex)
                  .arg(m_uploadBatchTotal)
                  .arg(file.name)
                  .arg(BackendFileAttachments::formatSize(actualSize))
            : QString("开始上传文件：%1（%2）")
                  .arg(file.name)
                  .arg(BackendFileAttachments::formatSize(actualSize)),
        themeColors(currentTheme()).textMuted
    );

    return true;
}


void BackendController::startNextFileUpload()
{
    if (m_uploadQueue.isEmpty()) {
        abortFileUpload("没有可上传的文件", false);
        return;
    }

    if (!m_state.connected || !m_transport.isConnected()) {
        abortFileUpload("连接已断开", false);
        return;
    }

    const PendingFile file = m_uploadQueue.takeFirst();

    ++m_uploadBatchIndex;

    if (!startSingleFileUpload(file)) {
        // startSingleFileUpload 失败时已通过 abortFileUpload 收尾。
        return;
    }
}


void BackendController::sendPendingAfterUpload()
{
    const QString text = m_pendingChatText;
    const QJsonArray images = m_pendingChatImages;
    const int imageCount = m_pendingImageCount;

    m_pendingChatText.clear();
    m_pendingChatImages = QJsonArray();
    m_pendingImageCount = 0;
    m_uploadBatchTotal = 0;
    m_uploadBatchIndex = 0;

    m_files.setLocked(false);
    m_files.clear();
    setUploadBusy(false);

    if (!m_state.connected || !m_transport.isConnected()) {
        return;
    }

    if (!text.isEmpty() && images.isEmpty()) {
        // 纯文本（含“请读取并理解以上文件”自动提示语）：发送普通 chat。
        sendRequest(
            makeChatRequest(
                m_state.userId,
                m_state.skKey,
                text
            )
        );

        appendChatUserMessage(m_ui, m_state, text);

        QJsonObject record;
        record.insert("role", "user");
        record.insert("content", text);
        m_state.displayMessages.append(record);

        m_ui.messageInput->clear();
        m_ui.messageInput->setFocus();
        m_ui.sendButton->setEnabled(false);
        return;
    }

    if (images.isEmpty()) {
        return;
    }

    const QString displayText = text.isEmpty()
        ? QString("（图片 %1 张）").arg(imageCount)
        : text;

    sendRequest(
        makeMultimodalHybridRequest(
            m_state.userId,
            m_state.skKey,
            text,
            images
        )
    );

    appendChatUserMessage(m_ui, m_state, displayText);

    QJsonObject record;
    record.insert("role", "user");
    record.insert("content", displayText);
    m_state.displayMessages.append(record);

    m_ui.messageInput->clear();
    m_ui.messageInput->setFocus();
    m_images.clear();
    m_ui.sendButton->setEnabled(false);
}


void BackendController::sendNextUploadChunk()
{
    if (!m_upload.valid || !m_upload.fileHandle.isOpen()) {
        return;
    }

    const qint64 totalChunks = uploadTotalChunks();

    if (totalChunks <= 0) {
        abortFileUpload("文件大小无效", true);
        return;
    }

    if (m_upload.nextIndex >= totalChunks) {
        finishFileUpload();
        return;
    }

    QByteArray chunk;
    const qint64 want = m_upload.chunkSize;

    while (chunk.size() < want) {
        const QByteArray part = m_upload.fileHandle.read(
            want - chunk.size()
        );

        if (part.isEmpty()) {
            break;
        }

        chunk += part;
    }

    if (chunk.isEmpty()) {
        abortFileUpload("读取本地文件失败", true);
        return;
    }

    m_upload.hash.addData(chunk);

    sendRequest(
        makeFileUploadChunkRequest(
            m_state.userId,
            m_state.skKey,
            m_upload.uploadId,
            m_upload.nextIndex,
            chunk.toBase64()
        )
    );

    ++m_upload.nextIndex;

    m_uploadTimeoutTimer.start(kUploadResponseTimeoutMs);
}


void BackendController::finishFileUpload()
{
    if (!m_upload.valid || m_upload.finishing) {
        return;
    }

    m_upload.finishing = true;

    if (m_upload.fileHandle.isOpen()) {
        m_upload.fileHandle.close();
    }

    const QString sha256 =
        QString::fromLatin1(m_upload.hash.result().toHex());

    if (m_ui.uploadProgressBar) {
        m_ui.uploadProgressBar->setValue(1000);
    }

    if (m_ui.uploadStatusLabel) {
        m_ui.uploadStatusLabel->setText("正在校验并保存…");
    }

    if (m_ui.uploadCancelButton) {
        m_ui.uploadCancelButton->setEnabled(false);
    }

    m_uploadTimeoutTimer.start(kUploadFinishTimeoutMs);

    sendRequest(
        makeFileUploadEndRequest(
            m_state.userId,
            m_state.skKey,
            m_upload.uploadId,
            sha256
        )
    );
}


void BackendController::handleFileUploadEvent(const QJsonObject &event)
{
    const QString type = event.value("type").toString();
    const QString uploadId =
        event.value("upload_id").toString();

    if (!m_upload.valid) {
        return;
    }

    if (!uploadId.isEmpty() &&
        uploadId != m_upload.uploadId) {
        return;
    }

    if (type == "file_upload_ready") {
        m_uploadTimeoutTimer.stop();

        const double chunk =
            event.value("chunk_size").toDouble(0);

        m_upload.chunkSize = chunk > 0
            ? static_cast<qint64>(chunk)
            : 0;

        if (m_upload.chunkSize <= 0) {
            abortFileUpload("服务器返回的分片大小无效", true);
            return;
        }

        if (m_ui.uploadProgressBar) {
            m_ui.uploadProgressBar->setRange(0, 1000);
            m_ui.uploadProgressBar->setValue(0);
        }

        if (m_ui.uploadStatusLabel) {
            m_ui.uploadStatusLabel->setText("正在上传 0%");
        }

        sendNextUploadChunk();
        return;
    }

    if (type == "file_upload_progress") {
        m_uploadTimeoutTimer.stop();

        const qint64 received = static_cast<qint64>(
            event.value("received").toDouble(0)
        );
        const qint64 total = static_cast<qint64>(
            event.value("total").toDouble(
                static_cast<double>(m_upload.file.size)
            )
        );

        m_upload.received = received;
        updateUploadProgress(received, total);

        if (m_upload.nextIndex < uploadTotalChunks()) {
            sendNextUploadChunk();
        } else {
            finishFileUpload();
        }
        return;
    }

    if (type == "file_upload_done") {
        m_uploadTimeoutTimer.stop();

        const QString storedName =
            event.value("stored_name").toString();
        const qint64 size = static_cast<qint64>(
            event.value("size").toDouble(0)
        );

        const QString displayName = storedName.isEmpty()
            ? m_upload.file.name
            : storedName;
        const qint64 displaySize = size > 0
            ? size
            : m_upload.file.size;

        if (m_upload.fileHandle.isOpen()) {
            m_upload.fileHandle.close();
        }

        resetUploadState();

        appendChatNotice(
            m_ui,
            m_state,
            m_uploadBatchTotal > 1
                ? QString("文件已上传（%1/%2）：%3（%4）")
                      .arg(m_uploadBatchIndex)
                      .arg(m_uploadBatchTotal)
                      .arg(displayName)
                      .arg(BackendFileAttachments::formatSize(
                          displaySize
                      ))
                : QString("文件已上传：%1（%2）")
                      .arg(displayName)
                      .arg(BackendFileAttachments::formatSize(
                          displaySize
                      )),
            themeColors(currentTheme()).accentHover
        );

        if (!m_uploadQueue.isEmpty()) {
            startNextFileUpload();
            return;
        }

        sendPendingAfterUpload();
        return;
    }

    if (type == "file_upload_error") {
        const QString message =
            event.value("message").toString();

        abortFileUpload(
            message.isEmpty()
                ? "服务器返回错误"
                : message,
            false
        );
        return;
    }

    if (type == "file_upload_cancelled") {
        m_uploadTimeoutTimer.stop();

        if (m_upload.fileHandle.isOpen()) {
            m_upload.fileHandle.close();
        }

        resetUploadState();
        m_uploadQueue.clear();
        m_uploadBatchTotal = 0;
        m_uploadBatchIndex = 0;
        m_pendingChatText.clear();
        m_pendingChatImages = QJsonArray();
        m_pendingImageCount = 0;
        m_files.setLocked(false);
        setUploadBusy(false);

        appendChatNotice(
            m_ui,
            m_state,
            "文件上传已取消",
            themeColors(currentTheme()).textMuted
        );
        return;
    }
}


void BackendController::updateUploadProgress(
    qint64 received,
    qint64 total
)
{
    if (total <= 0) {
        total = m_upload.file.size;
    }

    const int value = total > 0
        ? static_cast<int>(received * 1000 / total)
        : 0;

    if (m_ui.uploadProgressBar) {
        m_ui.uploadProgressBar->setRange(0, 1000);
        m_ui.uploadProgressBar->setValue(
            qBound(0, value, 1000)
        );
    }

    if (m_ui.uploadStatusLabel) {
        const double percent = total > 0
            ? 100.0 * received / total
            : 0.0;

        m_ui.uploadStatusLabel->setText(
            QString("正在上传 %1%  （%2 / %3）")
                .arg(percent, 0, 'f', 1)
                .arg(BackendFileAttachments::formatSize(
                    received
                ))
                .arg(BackendFileAttachments::formatSize(
                    total
                ))
        );
    }
}


void BackendController::setUploadBusy(bool busy)
{
    m_state.uploadBusy = busy;

    setHistoryControlsEnabled(m_ui, m_state);
    setAccountControlsEnabled(m_ui, m_state);

    if (m_ui.sendButton) {
        m_ui.sendButton->setEnabled(
            !busy &&
            m_state.connected &&
            !m_state.assistantActive
        );
    }

    if (m_ui.messageInput) {
        m_ui.messageInput->setEnabled(
            !busy && m_state.connected
        );
    }

    if (m_ui.attachButton) {
        m_ui.attachButton->setEnabled(
            !busy && m_state.connected
        );
    }

    if (m_ui.disconnectButton) {
        m_ui.disconnectButton->setEnabled(
            !busy && m_state.connected
        );
    }

    if (m_ui.uploadCancelButton) {
        m_ui.uploadCancelButton->setEnabled(busy);
    }
}


void BackendController::resetUploadState()
{
    m_uploadTimeoutTimer.stop();

    if (m_upload.fileHandle.isOpen()) {
        m_upload.fileHandle.close();
    }

    m_upload.fileHandle.setFileName(QString());
    m_upload.hash.reset();
    m_upload.uploadId.clear();
    m_upload.file = PendingFile();
    m_upload.chunkSize = 0;
    m_upload.received = 0;
    m_upload.nextIndex = 0;
    m_upload.finishing = false;
    m_upload.valid = false;

    if (m_ui.uploadProgressRow) {
        m_ui.uploadProgressRow->hide();
    }

    if (m_ui.uploadProgressBar) {
        m_ui.uploadProgressBar->setRange(0, 1000);
        m_ui.uploadProgressBar->setValue(0);
    }

    if (m_ui.uploadStatusLabel) {
        m_ui.uploadStatusLabel->clear();
    }

    if (m_ui.uploadFileNameLabel) {
        m_ui.uploadFileNameLabel->clear();
        m_ui.uploadFileNameLabel->setToolTip(QString());
    }
}


void BackendController::cancelFileUpload()
{
    if (!m_upload.valid && m_uploadQueue.isEmpty()) {
        return;
    }

    abortFileUpload("用户取消上传", true, true);
}


void BackendController::abortFileUpload(
    const QString &reason,
    bool notifyServer,
    bool userCancelled
)
{
    const bool hadUpload =
        m_upload.valid ||
        m_uploadBatchTotal > 0 ||
        !m_uploadQueue.isEmpty();

    if (m_upload.valid &&
        notifyServer &&
        m_transport.isConnected()) {
        sendRequest(
            makeFileUploadCancelRequest(
                m_state.userId,
                m_state.skKey,
                m_upload.uploadId
            )
        );
    }

    m_uploadTimeoutTimer.stop();

    if (m_upload.fileHandle.isOpen()) {
        m_upload.fileHandle.close();
    }

    resetUploadState();
    m_uploadQueue.clear();
    m_uploadBatchTotal = 0;
    m_uploadBatchIndex = 0;
    m_pendingChatText.clear();
    m_pendingChatImages = QJsonArray();
    m_pendingImageCount = 0;
    m_files.setLocked(false);
    setUploadBusy(false);

    if (!hadUpload) {
        return;
    }

    appendChatNotice(
        m_ui,
        m_state,
        userCancelled
            ? QString("文件上传已取消")
            : QString("文件上传失败：%1").arg(reason),
        userCancelled
            ? themeColors(currentTheme()).textMuted
            : themeColors(currentTheme()).error
    );
}
