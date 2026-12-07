#include "backend_controller.h"

#include "backend_event_handler.h"
#include "backend_renderer.h"

#include <QAbstractScrollArea>
#include <QAbstractSocket>
#include <QAction>
#include <QApplication>
#include <QBuffer>
#include <QClipboard>
#include <QDialog>
#include <QDir>
#include <QDragEnterEvent>
#include <QDragMoveEvent>
#include <QDropEvent>
#include <QEvent>
#include <QFile>
#include <QFileDialog>
#include <QFileInfo>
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
#include <QPushButton>
#include <QRegularExpression>
#include <QStringList>
#include <QTextEdit>
#include <QUrl>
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
// 与后端 config.py 中的多模态限制保持一致。
constexpr int kMaxImages = 4;
constexpr qint64 kMaxImageBytes = 5LL * 1024 * 1024;
constexpr int kMaxImageEdge = 1568;

// sk-key 最短长度（参考密钥为 sk- + 32 位）。
constexpr int kMinSkKeyLength = 20;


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

    // 剪贴板/拖拽中的图片数据
    if (mime->hasImage()) {
        const QImage image = qvariant_cast<QImage>(
            mime->imageData()
        );

        if (!image.isNull()) {
            addImage(image, "clipboard.png");
        }
    }

    // 拖拽进来的本地文件
    if (mime->hasUrls()) {
        for (const QUrl &url : mime->urls()) {
            if (url.isLocalFile()) {
                addFile(url.toLocalFile());
            }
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
}


void BackendController::bindUi(const BackendUiRefs &refs)
{
    m_ui = refs;

    // 附件管理器绑定附件栏容器。
    m_images.setContainer(refs.attachmentBar);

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

    // “+”按钮挂一个只有“传图”的菜单。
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
            m_images.addFromMime(mime);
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
            m_images.addFromMime(mime);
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

    sendRequest(makeConnectRequest(skKey));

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
        m_state.accountBusy) {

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
        m_state.accountBusy) {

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
    // 回答流式生成中或历史会话加载中，忽略本次发送
    if (m_state.assistantActive || m_state.historyBusy) {
        return;
    }

    const QString message =
        m_ui.messageInput->toPlainText().trimmed();
    const bool hasImages = !m_images.isEmpty();

    if (message.isEmpty() && !hasImages) {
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
    if (!m_state.connected) {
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
    return m_state.connected &&
           m_transport.isConnected() &&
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

    beginHistoryRequest(
        makeHistoryNewRequest(m_state.userId, m_state.skKey)
    );
}


void BackendController::onRefreshHistoryClicked()
{
    if (!canStartHistoryRequest()) {
        return;
    }

    beginHistoryRequest(
        makeHistoryListRequest(m_state.userId, m_state.skKey)
    );
}


void BackendController::onSaveConversationClicked()
{
    if (!canStartHistoryRequest()) {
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
        makeHistoryLoadRequest(
            m_state.userId,
            m_state.skKey,
            conversationId
        )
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

    // tool_call_request 需要 Controller 立即处理，
    // 其余事件统一交给事件处理器。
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


void BackendController::onTransportDisconnected()
{
    m_pendingAuthRequest = QJsonObject();
    m_state.authBusy = false;

    m_images.clear();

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

    fprintf(stdout, "[Harness] Backend disconnected\n");

    fflush(stdout);
}


void BackendController::onTransportError(const QString &message)
{
    m_pendingAuthRequest = QJsonObject();
    m_state.authBusy = false;
    m_socketFailureNotified = true;

    m_images.clear();

    setBackendUiUnauthenticated(m_ui, m_state);

    setAuthStatus(
        m_ui,
        QString("连接错误：%1").arg(message)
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
        !m_state.activeToolCallId.isEmpty()) {

        appendChatNotice(
            m_ui,
            m_state,
            "正在生成或执行工具，请结束后再切换主题",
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

    sendRequest(
        makeToolCallResultRequest(
            m_state.userId,
            m_state.skKey,
            callId,
            result
        )
    );
}
