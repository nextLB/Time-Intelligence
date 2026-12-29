
#include "main_window.h"

#include "Backend/backend_tools.h"
#include "harness_version.h"
#include "ui_theme.h"

#include <QAbstractItemView>
#include <QAction>
#include <QActionGroup>
#include <QBoxLayout>
#include <QCheckBox>
#include <QColor>
#include <QComboBox>
#include <QDialog>
#include <QFontMetrics>
#include <QFrame>
#include <QGridLayout>
#include <QGuiApplication>
#include <QHBoxLayout>
#include <QIntValidator>
#include <QLabel>
#include <QLayout>
#include <QLineEdit>
#include <QListWidget>
#include <QMenu>
#include <QPaintEvent>
#include <QPainter>
#include <QPlainTextEdit>
#include <QPoint>
#include <QProgressBar>
#include <QPushButton>
#include <QResizeEvent>
#include <QScreen>
#include <QScrollArea>
#include <QSizePolicy>
#include <QStackedWidget>
#include <QTabWidget>
#include <QTextEdit>
#include <QTextOption>
#include <QToolButton>
#include <QVBoxLayout>
#include <QWidget>


// ============================================================
// 主窗口：只负责搭建界面，不处理业务逻辑
//
// 登录后的布局参考 WorkBuddy / DeepSeek：
//   - 左侧栏：品牌 + 菜单 + 新建对话 + 历史列表 + 底部账号区
//   - 右侧：独立聊天卡片，与侧栏留出明显间距
//   - sk-key 连接设置收进左上角菜单
// ============================================================

BadgeButton::BadgeButton(
    const QString &text,
    QWidget *parent
)
    : QPushButton(text, parent)
{
}


void BadgeButton::setBadgeCount(int count)
{
    const int normalized = qMax(0, count);

    if (m_badgeCount == normalized) {
        return;
    }

    m_badgeCount = normalized;
    update();
}


int BadgeButton::badgeCount() const
{
    return m_badgeCount;
}


void BadgeButton::paintEvent(QPaintEvent *event)
{
    QPushButton::paintEvent(event);

    if (m_badgeCount <= 0) {
        return;
    }

    QPainter painter(this);
    painter.setRenderHint(QPainter::Antialiasing, true);

    const QString text = m_badgeCount > 99
        ? QStringLiteral("99+")
        : QString::number(m_badgeCount);

    QFont badgeFont = font();
    badgeFont.setPixelSize(10);
    badgeFont.setBold(true);
    painter.setFont(badgeFont);

    const QFontMetrics metrics(badgeFont);
    const int badgeHeight = 16;
    const int badgeWidth = qMax(
        badgeHeight,
        metrics.horizontalAdvance(text) + 8
    );

    const int x = qMax(2, width() - badgeWidth - 6);
    const int y = 4;

    const QRectF badgeRect(x, y, badgeWidth, badgeHeight);

    painter.setPen(Qt::NoPen);
    painter.setBrush(QColor(themeColors(currentTheme()).error));
    painter.drawRoundedRect(
        badgeRect,
        badgeHeight / 2.0,
        badgeHeight / 2.0
    );

    painter.setPen(QColor("#FFFFFF"));
    painter.drawText(badgeRect, Qt::AlignCenter, text);
}


MainWindow::MainWindow(QWidget *parent)
    : QMainWindow(parent)
{
    setObjectName("mainWindow");
    setWindowTitle(QString::fromUtf8(HARNESS_FULL_NAME));
    setMinimumSize(320, 480);

    if (QScreen *screen = QGuiApplication::primaryScreen()) {
        const QRect available = screen->availableGeometry();

        resize(
            qMin(1280, available.width()),
            qMin(800, available.height())
        );
    } else {
        resize(1280, 800);
    }

    auto *rootSurface = new QWidget(this);

    rootSurface->setObjectName("rootSurface");
    rootSurface->setAttribute(Qt::WA_StyledBackground, true);

    auto *rootLayout = new QVBoxLayout(rootSurface);

    m_rootLayout = rootLayout;

    rootLayout->setContentsMargins(14, 14, 14, 14);
    rootLayout->setSpacing(12);


    // --------------------------------------------------------
    // 1. 页面容器：登录页 / 聊天页
    // --------------------------------------------------------

    auto *pages = new QStackedWidget(rootSurface);

    pages->setObjectName("pages");


    // --------------------------------------------------------
    // 1.1 登录 / 注册页
    // --------------------------------------------------------

    auto *authPage = new QWidget(pages);

    authPage->setObjectName("authPage");
    authPage->setAttribute(Qt::WA_StyledBackground, true);

    auto *authPageLayout = new QVBoxLayout(authPage);

    authPageLayout->setContentsMargins(0, 0, 0, 0);
    authPageLayout->addStretch(1);

    // 去掉全局标题栏后，登录页保留品牌标识
    auto *authBrandLabel = new QLabel(
        QString::fromUtf8(HARNESS_FULL_NAME),
        authPage
    );

    authBrandLabel->setObjectName("authBrandLabel");
    authBrandLabel->setAlignment(Qt::AlignCenter);

    authPageLayout->addWidget(authBrandLabel);
    authPageLayout->addSpacing(18);

    auto *authRow = new QHBoxLayout();

    authRow->addStretch(1);

    auto *authCard = new QWidget(authPage);

    authCard->setObjectName("authCard");
    authCard->setAttribute(Qt::WA_StyledBackground, true);
    authCard->setMinimumWidth(0);
    authCard->setMaximumWidth(470);
    authCard->setSizePolicy(
        QSizePolicy::Expanding,
        QSizePolicy::Preferred
    );

    m_authCard = authCard;

    auto *authCardLayout = new QVBoxLayout(authCard);

    authCardLayout->setContentsMargins(28, 26, 28, 24);
    authCardLayout->setSpacing(14);

    auto *authTitleLabel = new QLabel("账号登录 / 注册", authCard);

    authTitleLabel->setObjectName("authTitleLabel");
    authTitleLabel->setAlignment(Qt::AlignCenter);

    auto *authTabs = new QTabWidget(authCard);

    authTabs->setObjectName("authTabs");

    // 登录 Tab
    auto *loginTab = new QWidget(authTabs);

    auto *loginLayout = new QVBoxLayout(loginTab);

    loginLayout->setContentsMargins(2, 14, 2, 2);
    loginLayout->setSpacing(10);

    // 已保存账号：下拉选择 + 删除本地记忆
    auto *savedAccountRow = new QHBoxLayout();

    savedAccountRow->setSpacing(8);

    auto *savedAccountCombo = new QComboBox(loginTab);

    savedAccountCombo->setObjectName("savedAccountCombo");
    savedAccountCombo->setFixedHeight(36);
    savedAccountCombo->setSizePolicy(
        QSizePolicy::Expanding,
        QSizePolicy::Fixed
    );

    auto *deleteSavedAccountButton = new QPushButton(
        "删除",
        loginTab
    );

    deleteSavedAccountButton->setObjectName(
        "deleteSavedAccountButton"
    );
    deleteSavedAccountButton->setFixedHeight(36);
    deleteSavedAccountButton->setMinimumWidth(56);
    deleteSavedAccountButton->setCursor(
        Qt::PointingHandCursor
    );

    savedAccountRow->addWidget(savedAccountCombo, 1);
    savedAccountRow->addWidget(deleteSavedAccountButton);

    loginLayout->addLayout(savedAccountRow);

    auto *loginAccountInput = new QLineEdit(loginTab);

    loginAccountInput->setObjectName("loginAccountInput");
    loginAccountInput->setPlaceholderText("邮箱或用户名");
    loginAccountInput->setFixedHeight(36);

    auto *loginPasswordInput = new QLineEdit(loginTab);

    loginPasswordInput->setObjectName("loginPasswordInput");
    loginPasswordInput->setPlaceholderText("密码");
    loginPasswordInput->setEchoMode(QLineEdit::Password);
    loginPasswordInput->setFixedHeight(36);

    auto *rememberPasswordCheck = new QCheckBox(
        "记住密码",
        loginTab
    );

    rememberPasswordCheck->setObjectName(
        "rememberPasswordCheck"
    );
    rememberPasswordCheck->setCursor(
        Qt::PointingHandCursor
    );
    rememberPasswordCheck->setChecked(true);

    auto *loginButton = new QPushButton("登录", loginTab);

    loginButton->setObjectName("loginButton");
    loginButton->setFixedHeight(36);
    loginButton->setCursor(Qt::PointingHandCursor);

    auto *forgotPasswordButton = new QPushButton(
        "忘记密码？",
        loginTab
    );

    forgotPasswordButton->setObjectName("forgotPasswordButton");
    forgotPasswordButton->setFlat(true);
    forgotPasswordButton->setCursor(Qt::PointingHandCursor);
    forgotPasswordButton->setToolTip("通过注册邮箱验证码重置密码");

    auto *loginOptionsRow = new QHBoxLayout();

    loginOptionsRow->setContentsMargins(0, 0, 0, 0);
    loginOptionsRow->setSpacing(8);
    loginOptionsRow->addWidget(rememberPasswordCheck);
    loginOptionsRow->addStretch(1);
    loginOptionsRow->addWidget(forgotPasswordButton);

    loginLayout->addWidget(loginAccountInput);
    loginLayout->addWidget(loginPasswordInput);
    loginLayout->addLayout(loginOptionsRow);
    loginLayout->addWidget(loginButton);
    loginLayout->addStretch(1);

    authTabs->addTab(loginTab, "登录");

    // 注册 Tab
    auto *registerTab = new QWidget(authTabs);

    auto *registerLayout = new QVBoxLayout(registerTab);

    registerLayout->setContentsMargins(2, 14, 2, 2);
    registerLayout->setSpacing(10);

    auto *registerEmailInput = new QLineEdit(registerTab);

    registerEmailInput->setObjectName("registerEmailInput");
    registerEmailInput->setPlaceholderText("邮箱");
    registerEmailInput->setFixedHeight(36);

    auto *codeRow = new QHBoxLayout();

    codeRow->setSpacing(8);

    auto *registerCodeInput = new QLineEdit(registerTab);

    registerCodeInput->setObjectName("registerCodeInput");
    registerCodeInput->setPlaceholderText("邮箱验证码");
    registerCodeInput->setFixedHeight(36);

    auto *sendCodeButton = new QPushButton(
        "发送验证码",
        registerTab
    );

    sendCodeButton->setObjectName("sendCodeButton");
    sendCodeButton->setFixedHeight(36);
    sendCodeButton->setMinimumWidth(110);
    sendCodeButton->setCursor(Qt::PointingHandCursor);

    codeRow->addWidget(registerCodeInput, 1);
    codeRow->addWidget(sendCodeButton);

    auto *registerUsernameInput = new QLineEdit(registerTab);

    registerUsernameInput->setObjectName(
        "registerUsernameInput"
    );
    registerUsernameInput->setPlaceholderText(
        "用户名（2~32 个字符）"
    );
    registerUsernameInput->setFixedHeight(36);

    auto *registerPasswordInput = new QLineEdit(registerTab);

    registerPasswordInput->setObjectName(
        "registerPasswordInput"
    );
    registerPasswordInput->setPlaceholderText(
        "密码（至少 8 位）"
    );
    registerPasswordInput->setEchoMode(QLineEdit::Password);
    registerPasswordInput->setFixedHeight(36);

    auto *registerButton = new QPushButton("注册", registerTab);

    registerButton->setObjectName("registerButton");
    registerButton->setFixedHeight(36);
    registerButton->setCursor(Qt::PointingHandCursor);

    registerLayout->addWidget(registerEmailInput);
    registerLayout->addLayout(codeRow);
    registerLayout->addWidget(registerUsernameInput);
    registerLayout->addWidget(registerPasswordInput);
    registerLayout->addWidget(registerButton);
    registerLayout->addStretch(1);

    authTabs->addTab(registerTab, "注册");

    auto *authStatusLabel = new QLabel(
        "请登录，或注册一个新账号",
        authCard
    );

    authStatusLabel->setObjectName("authStatusLabel");
    authStatusLabel->setWordWrap(true);
    authStatusLabel->setAlignment(Qt::AlignCenter);

    authCardLayout->addWidget(authTitleLabel);
    authCardLayout->addWidget(authTabs);
    authCardLayout->addWidget(authStatusLabel);

    authRow->addWidget(authCard);
    authRow->addStretch(1);

    authPageLayout->addLayout(authRow);
    authPageLayout->addStretch(1);


    // --------------------------------------------------------
    // 1.2 聊天页
    // --------------------------------------------------------

    auto *chatPage = new QWidget(pages);

    chatPage->setObjectName("chatPage");

    auto *chatLayout = new QVBoxLayout(chatPage);

    chatLayout->setContentsMargins(0, 0, 0, 0);
    chatLayout->setSpacing(12);

    // 手机顶栏：菜单 / 状态 / 历史。
    // 桌面和紧凑模式隐藏，不占用高度。
    auto *chatTopBar = new QWidget(chatPage);

    chatTopBar->setObjectName("chatTopBar");
    chatTopBar->setAttribute(Qt::WA_StyledBackground, true);
    chatTopBar->setFixedHeight(38);

    m_chatTopBar = chatTopBar;

    auto *chatTopLayout = new QHBoxLayout(chatTopBar);

    chatTopLayout->setContentsMargins(0, 0, 0, 0);
    chatTopLayout->setSpacing(6);

    auto *phoneMenuButton = new QToolButton(chatTopBar);

    phoneMenuButton->setObjectName("phoneMenuButton");
    phoneMenuButton->setText("菜单");
    phoneMenuButton->setFixedSize(56, 30);
    phoneMenuButton->setCursor(Qt::PointingHandCursor);
    phoneMenuButton->setToolTip("菜单");

    m_phoneMenuButton = phoneMenuButton;

    auto *phoneTitleLabel = new QLabel(
        QString::fromUtf8(HARNESS_SHORT_NAME),
        chatTopBar
    );

    phoneTitleLabel->setObjectName("phoneTitleLabel");
    phoneTitleLabel->setAlignment(Qt::AlignCenter);

    auto *historyToggleButton = new QPushButton("历史", chatTopBar);

    historyToggleButton->setObjectName("phoneHistoryButton");
    historyToggleButton->setFixedHeight(28);
    historyToggleButton->setMinimumWidth(56);
    historyToggleButton->setCursor(Qt::PointingHandCursor);

    m_historyToggleButton = historyToggleButton;

    chatTopLayout->addWidget(phoneMenuButton);
    chatTopLayout->addStretch(1);
    chatTopLayout->addWidget(phoneTitleLabel);
    chatTopLayout->addStretch(1);
    chatTopLayout->addWidget(historyToggleButton);

    chatTopBar->hide();

    chatLayout->addWidget(chatTopBar);


    // --------------------------------------------------------
    // 1.3 主区域：左侧栏 + 右侧聊天卡片
    // --------------------------------------------------------

    auto *mainArea = new QWidget(chatPage);

    mainArea->setObjectName("mainArea");
    mainArea->setAttribute(Qt::WA_StyledBackground, true);

    auto *mainLayout = new QHBoxLayout(mainArea);

    m_mainLayout = mainLayout;

    mainLayout->setContentsMargins(0, 0, 0, 0);
    mainLayout->setSpacing(20);


    // 1.3.1 左侧栏（沿用 historyPanel 对象名，保持原有样式命名）
    auto *sidebar = new QWidget(mainArea);

    sidebar->setObjectName("historyPanel");
    sidebar->setAttribute(Qt::WA_StyledBackground, true);
    sidebar->setFixedWidth(280);

    m_historyPanel = sidebar;

    auto *sidebarLayout = new QVBoxLayout(sidebar);

    sidebarLayout->setContentsMargins(12, 12, 12, 12);
    sidebarLayout->setSpacing(8);

    // 品牌行：品牌 + 左上角菜单
    auto *brandRow = new QWidget(sidebar);

    brandRow->setObjectName("brandRow");

    auto *brandRowLayout = new QHBoxLayout(brandRow);

    brandRowLayout->setContentsMargins(2, 0, 2, 0);
    brandRowLayout->setSpacing(8);

    auto *brandTitle = new QLabel(
        QString::fromUtf8(HARNESS_PRODUCT_NAME),
        brandRow
    );

    brandTitle->setObjectName("brandTitle");

    auto *menuButton = new QToolButton(brandRow);

    menuButton->setObjectName("sidebarMenuButton");
    menuButton->setText("☰ 菜单");
    menuButton->setFixedSize(76, 32);
    menuButton->setCursor(Qt::PointingHandCursor);
    menuButton->setToolTip("菜单");

    m_menuButton = menuButton;

    brandRowLayout->addWidget(brandTitle);
    brandRowLayout->addStretch(1);
    brandRowLayout->addWidget(menuButton);

    sidebarLayout->addWidget(brandRow);

    // 新建对话
    auto *newConversationButton = new QPushButton(
        "＋ 新建对话",
        sidebar
    );

    newConversationButton->setObjectName("newConversationButton");
    newConversationButton->setFixedHeight(36);
    newConversationButton->setCursor(Qt::PointingHandCursor);
    newConversationButton->setEnabled(false);

    sidebarLayout->addWidget(newConversationButton);

    // App 内工单入口
    auto *workOrderButton = new QPushButton("工单", sidebar);
    workOrderButton->setObjectName("workOrderButton");
    workOrderButton->setFixedHeight(36);
    workOrderButton->setCursor(Qt::PointingHandCursor);
    sidebarLayout->addWidget(workOrderButton);

    // App 内钉钉信箱入口（未读数量通过按钮文本提示）
    auto *mailboxButton = new BadgeButton("钉钉信箱", sidebar);
    mailboxButton->setObjectName("mailboxButton");
    mailboxButton->setFixedHeight(36);
    mailboxButton->setCursor(Qt::PointingHandCursor);
    mailboxButton->setToolTip("查看钉钉审批提醒信箱");
    sidebarLayout->addWidget(mailboxButton);

    // 历史标题 + 刷新 / 保存
    auto *historyHeaderRow = new QHBoxLayout();

    historyHeaderRow->setSpacing(8);

    auto *historyTitleLabel = new QLabel("历史对话", sidebar);

    historyTitleLabel->setObjectName("historyTitleLabel");

    auto *refreshHistoryButton = new QPushButton("刷新", sidebar);

    refreshHistoryButton->setObjectName("refreshHistoryButton");
    refreshHistoryButton->setFixedHeight(26);
    refreshHistoryButton->setCursor(Qt::PointingHandCursor);
    refreshHistoryButton->setEnabled(false);

    auto *saveConversationButton = new QPushButton("保存", sidebar);

    saveConversationButton->setObjectName("saveConversationButton");
    saveConversationButton->setFixedHeight(26);
    saveConversationButton->setCursor(Qt::PointingHandCursor);
    saveConversationButton->setEnabled(false);

    historyHeaderRow->addWidget(historyTitleLabel);
    historyHeaderRow->addStretch(1);
    historyHeaderRow->addWidget(refreshHistoryButton);
    historyHeaderRow->addWidget(saveConversationButton);

    sidebarLayout->addLayout(historyHeaderRow);

    auto *currentConversationLabel = new QLabel(
        "当前：未连接",
        sidebar
    );

    currentConversationLabel->setObjectName(
        "currentConversationLabel"
    );
    currentConversationLabel->setWordWrap(false);

    sidebarLayout->addWidget(currentConversationLabel);

    auto *conversationList = new ConversationListWidget(sidebar);

    conversationList->setObjectName("conversationList");
    conversationList->setSelectionMode(
        QAbstractItemView::SingleSelection
    );
    conversationList->setHorizontalScrollBarPolicy(
        Qt::ScrollBarAlwaysOff
    );
    conversationList->setWordWrap(true);
    conversationList->setEnabled(false);

    sidebarLayout->addWidget(conversationList, 1);

    // 分隔线
    auto *sidebarSeparator = new QFrame(sidebar);

    sidebarSeparator->setObjectName("sidebarSeparator");
    sidebarSeparator->setFrameShape(QFrame::HLine);
    sidebarSeparator->setFixedHeight(1);

    sidebarLayout->addWidget(sidebarSeparator);

    // 底部账号区：头像 + 用户名/模型 + 个人信息 + 切换账号
    auto *accountRow = new QWidget(sidebar);

    accountRow->setObjectName("accountRow");

    auto *accountRowLayout = new QHBoxLayout(accountRow);

    accountRowLayout->setContentsMargins(2, 4, 2, 2);
    accountRowLayout->setSpacing(8);

    auto *accountAvatarLabel = new QLabel("?", accountRow);

    accountAvatarLabel->setObjectName("accountAvatar");
    accountAvatarLabel->setFixedSize(32, 32);
    accountAvatarLabel->setAlignment(Qt::AlignCenter);

    auto *userIdLabel = new QLabel("未登录", accountRow);

    userIdLabel->setObjectName("userIdLabel");
    userIdLabel->setSizePolicy(
        QSizePolicy::Expanding,
        QSizePolicy::Preferred
    );

    auto *profileButton = new QPushButton("⚙", accountRow);

    profileButton->setObjectName("profileButton");
    profileButton->setFixedSize(30, 30);
    profileButton->setCursor(Qt::PointingHandCursor);
    profileButton->setToolTip("个人信息");
    profileButton->setEnabled(false);

    auto *logoutButton = new QPushButton("切换", accountRow);

    logoutButton->setObjectName("logoutButton");
    logoutButton->setFixedHeight(30);
    logoutButton->setCursor(Qt::PointingHandCursor);
    logoutButton->setEnabled(false);

    accountRowLayout->addWidget(accountAvatarLabel);
    accountRowLayout->addWidget(userIdLabel, 1);
    accountRowLayout->addWidget(profileButton);
    accountRowLayout->addWidget(logoutButton);

    sidebarLayout->addWidget(accountRow);

    mainLayout->addWidget(sidebar);


    // 1.3.2 右侧聊天卡片
    auto *homeCanvas = new QWidget(mainArea);

    homeCanvas->setObjectName("homeCanvas");
    homeCanvas->setAttribute(Qt::WA_StyledBackground, true);

    m_homeCanvas = homeCanvas;

    auto *homeLayout = new QVBoxLayout(homeCanvas);

    m_homeLayout = homeLayout;

    homeLayout->setContentsMargins(28, 28, 28, 24);
    homeLayout->setSpacing(14);

    auto *chatView = new QTextEdit(homeCanvas);

    chatView->setObjectName("chatView");
    chatView->setReadOnly(true);
    chatView->setWordWrapMode(
        QTextOption::WrapAtWordBoundaryOrAnywhere
    );
    chatView->setSizePolicy(
        QSizePolicy::Expanding,
        QSizePolicy::Expanding
    );

    homeLayout->addWidget(chatView);

    auto *composerPanel = new QWidget(homeCanvas);

    composerPanel->setObjectName("composerPanel");
    composerPanel->setAttribute(
        Qt::WA_StyledBackground,
        true
    );
    composerPanel->setMaximumWidth(1400);
    composerPanel->setSizePolicy(
        QSizePolicy::Expanding,
        QSizePolicy::Fixed
    );

    auto *composerLayout = new QVBoxLayout(composerPanel);

    m_composerLayout = composerLayout;

    composerLayout->setContentsMargins(16, 12, 16, 12);
    composerLayout->setSpacing(10);

    auto *engineStatusLabel = new QLabel("", composerPanel);

    engineStatusLabel->setObjectName("engineStatusLabel");
    engineStatusLabel->setWordWrap(true);
    engineStatusLabel->hide();

    composerLayout->addWidget(engineStatusLabel);

    // 图片附件栏：内层 QHBoxLayout 横向排列缩略图，
    // 外层 QScrollArea 支持最多 50 张图片时横向滚动。
    auto *attachmentBar = new QWidget;

    attachmentBar->setObjectName("attachmentBar");
    attachmentBar->setAttribute(Qt::WA_StyledBackground, true);
    attachmentBar->hide();

    auto *attachmentLayout = new QHBoxLayout(attachmentBar);

    attachmentLayout->setContentsMargins(0, 0, 0, 0);
    attachmentLayout->setSpacing(8);

    auto *attachmentScroll = new QScrollArea(composerPanel);

    attachmentScroll->setObjectName("attachmentScroll");
    attachmentScroll->setFrameShape(QFrame::NoFrame);
    attachmentScroll->setWidgetResizable(true);
    attachmentScroll->setHorizontalScrollBarPolicy(
        Qt::ScrollBarAsNeeded
    );
    attachmentScroll->setVerticalScrollBarPolicy(
        Qt::ScrollBarAlwaysOff
    );
    attachmentScroll->setFixedHeight(112);
    attachmentScroll->viewport()->setAutoFillBackground(false);
    attachmentScroll->setWidget(attachmentBar);
    attachmentScroll->hide();

    composerLayout->addWidget(attachmentScroll);

    // 文件附件栏（文档附件）：同样放在滚动容器内，
    // 支持最多 10 个文件横向滚动。
    auto *fileAttachmentBar = new QWidget;

    fileAttachmentBar->setObjectName("fileAttachmentBar");
    fileAttachmentBar->setAttribute(Qt::WA_StyledBackground, true);
    fileAttachmentBar->hide();

    auto *fileAttachmentLayout = new QHBoxLayout(fileAttachmentBar);

    fileAttachmentLayout->setContentsMargins(0, 0, 0, 0);
    fileAttachmentLayout->setSpacing(8);

    auto *fileAttachmentScroll = new QScrollArea(composerPanel);

    fileAttachmentScroll->setObjectName("fileAttachmentScroll");
    fileAttachmentScroll->setFrameShape(QFrame::NoFrame);
    fileAttachmentScroll->setWidgetResizable(true);
    fileAttachmentScroll->setHorizontalScrollBarPolicy(
        Qt::ScrollBarAsNeeded
    );
    fileAttachmentScroll->setVerticalScrollBarPolicy(
        Qt::ScrollBarAlwaysOff
    );
    fileAttachmentScroll->setFixedHeight(64);
    fileAttachmentScroll->viewport()->setAutoFillBackground(false);
    fileAttachmentScroll->setWidget(fileAttachmentBar);
    fileAttachmentScroll->hide();

    composerLayout->addWidget(fileAttachmentScroll);

    // 文件上传进度行
    auto *uploadProgressRow = new QWidget(composerPanel);

    uploadProgressRow->setObjectName("uploadProgressRow");
    uploadProgressRow->setAttribute(Qt::WA_StyledBackground, true);
    uploadProgressRow->hide();

    auto *uploadLayout = new QVBoxLayout(uploadProgressRow);

    uploadLayout->setContentsMargins(0, 0, 0, 0);
    uploadLayout->setSpacing(4);

    auto *uploadTopRow = new QHBoxLayout();

    auto *uploadFileNameLabel = new QLabel(uploadProgressRow);

    uploadFileNameLabel->setObjectName("uploadFileNameLabel");
    uploadFileNameLabel->setMinimumWidth(0);
    uploadFileNameLabel->setSizePolicy(
        QSizePolicy::Ignored,
        QSizePolicy::Preferred
    );

    auto *uploadCancelButton = new QPushButton(
        "取消",
        uploadProgressRow
    );

    uploadCancelButton->setObjectName("uploadCancelButton");
    uploadCancelButton->setFixedHeight(26);
    uploadCancelButton->setCursor(Qt::PointingHandCursor);

    uploadTopRow->addWidget(uploadFileNameLabel, 1);
    uploadTopRow->addWidget(uploadCancelButton);

    auto *uploadProgressBar = new QProgressBar(uploadProgressRow);

    uploadProgressBar->setObjectName("uploadProgressBar");
    uploadProgressBar->setRange(0, 1000);
    uploadProgressBar->setValue(0);
    uploadProgressBar->setTextVisible(false);
    uploadProgressBar->setFixedHeight(10);

    auto *uploadStatusLabel = new QLabel(uploadProgressRow);

    uploadStatusLabel->setObjectName("uploadStatusLabel");

    uploadLayout->addLayout(uploadTopRow);
    uploadLayout->addWidget(uploadProgressBar);
    uploadLayout->addWidget(uploadStatusLabel);

    composerLayout->addWidget(uploadProgressRow);

    auto *messageInput = new QPlainTextEdit(composerPanel);

    m_messageInput = messageInput;

    messageInput->setObjectName("messageInput");
    messageInput->setPlaceholderText(
        "输入消息……（Enter 发送，Ctrl+Enter 换行）"
    );
    messageInput->setFixedHeight(82);
    messageInput->setTabChangesFocus(false);

    composerLayout->addWidget(messageInput);

    auto *buttonLayout = new QHBoxLayout();

    buttonLayout->addStretch(1);

    auto *attachButton = new QPushButton("+", composerPanel);

    attachButton->setObjectName("attachButton");
    attachButton->setCursor(Qt::PointingHandCursor);
    attachButton->setFixedSize(36, 36);
    attachButton->setToolTip("添加图片或文件");

    buttonLayout->addWidget(attachButton);

    auto *sendButton = new QPushButton("发送", composerPanel);

    sendButton->setObjectName("sendButton");
    sendButton->setCursor(Qt::PointingHandCursor);
    sendButton->setMinimumWidth(88);
    sendButton->setFixedHeight(36);
    sendButton->setEnabled(false);

    buttonLayout->addWidget(sendButton);

    composerLayout->addLayout(buttonLayout);

    auto *composerRow = new QHBoxLayout();

    m_composerRow = composerRow;

    composerRow->addStretch(1);
    composerRow->addWidget(composerPanel);
    composerRow->addStretch(1);

    homeLayout->addLayout(composerRow);
    homeLayout->setStretch(0, 1);

    mainLayout->addWidget(homeCanvas, 1);

    chatLayout->addWidget(mainArea, 1);

    pages->addWidget(authPage);
    pages->addWidget(chatPage);
    pages->setCurrentWidget(authPage);

    rootLayout->addWidget(pages);
    rootLayout->setStretch(0, 1);

    setCentralWidget(rootSurface);


    // --------------------------------------------------------
    // 2. 个人信息弹窗
    // --------------------------------------------------------

    auto *profileDialog = new QDialog(this);

    profileDialog->setObjectName("profileDialog");
    profileDialog->setWindowTitle("个人信息");
    profileDialog->setModal(true);
    profileDialog->setFixedWidth(420);

    m_profileDialog = profileDialog;

    auto *profileLayout = new QVBoxLayout(profileDialog);

    profileLayout->setContentsMargins(24, 22, 24, 20);
    profileLayout->setSpacing(10);

    auto *profileTitleLabel = new QLabel(
        "个人信息",
        profileDialog
    );

    profileTitleLabel->setObjectName("profileTitleLabel");
    profileTitleLabel->setAlignment(Qt::AlignCenter);

    auto *profileAccountIdLabel = new QLabel(
        "账号 ID：-",
        profileDialog
    );

    profileAccountIdLabel->setObjectName("profileInfoLabel");

    auto *profileEmailLabel = new QLabel(
        "邮箱：-",
        profileDialog
    );

    profileEmailLabel->setObjectName("profileInfoLabel");

    auto *profileUsernameInput = new QLineEdit(profileDialog);

    profileUsernameInput->setObjectName("profileUsernameInput");
    profileUsernameInput->setPlaceholderText("用户名");
    profileUsernameInput->setFixedHeight(34);

    auto *profileSaveButton = new QPushButton(
        "保存用户名",
        profileDialog
    );

    profileSaveButton->setObjectName("profileSaveButton");
    profileSaveButton->setFixedHeight(34);
    profileSaveButton->setCursor(Qt::PointingHandCursor);

    auto *passwordTitleLabel = new QLabel(
        "修改密码",
        profileDialog
    );

    passwordTitleLabel->setObjectName("profileSectionLabel");

    auto *profileOldPasswordInput = new QLineEdit(profileDialog);

    profileOldPasswordInput->setObjectName(
        "profileOldPasswordInput"
    );
    profileOldPasswordInput->setPlaceholderText("原密码");
    profileOldPasswordInput->setEchoMode(QLineEdit::Password);
    profileOldPasswordInput->setFixedHeight(34);

    auto *profileNewPasswordInput = new QLineEdit(profileDialog);

    profileNewPasswordInput->setObjectName(
        "profileNewPasswordInput"
    );
    profileNewPasswordInput->setPlaceholderText(
        "新密码（至少 8 位）"
    );
    profileNewPasswordInput->setEchoMode(QLineEdit::Password);
    profileNewPasswordInput->setFixedHeight(34);

    auto *profileChangePasswordButton = new QPushButton(
        "修改密码",
        profileDialog
    );

    profileChangePasswordButton->setObjectName(
        "profileChangePasswordButton"
    );
    profileChangePasswordButton->setFixedHeight(34);
    profileChangePasswordButton->setCursor(
        Qt::PointingHandCursor
    );

    auto *profileStatusLabel = new QLabel("", profileDialog);

    profileStatusLabel->setObjectName("profileStatusLabel");
    profileStatusLabel->setWordWrap(true);

    auto *profileCloseButton = new QPushButton(
        "关闭",
        profileDialog
    );

    profileCloseButton->setObjectName("profileCloseButton");
    profileCloseButton->setFixedHeight(34);
    profileCloseButton->setCursor(Qt::PointingHandCursor);

    profileLayout->addWidget(profileTitleLabel);
    profileLayout->addWidget(profileAccountIdLabel);
    profileLayout->addWidget(profileEmailLabel);
    profileLayout->addWidget(profileUsernameInput);
    profileLayout->addWidget(profileSaveButton);
    profileLayout->addWidget(passwordTitleLabel);
    profileLayout->addWidget(profileOldPasswordInput);
    profileLayout->addWidget(profileNewPasswordInput);
    profileLayout->addWidget(profileChangePasswordButton);
    profileLayout->addWidget(profileStatusLabel);
    profileLayout->addWidget(profileCloseButton);

    profileDialog->hide();


    // --------------------------------------------------------
    // 2.5 重置密码弹窗（忘记密码）
    // --------------------------------------------------------

    auto *resetPasswordDialog = new QDialog(this);

    resetPasswordDialog->setObjectName("resetPasswordDialog");
    resetPasswordDialog->setWindowTitle("重置密码");
    resetPasswordDialog->setModal(true);
    resetPasswordDialog->setFixedWidth(420);

    m_resetPasswordDialog = resetPasswordDialog;

    auto *resetLayout = new QVBoxLayout(resetPasswordDialog);

    resetLayout->setContentsMargins(24, 22, 24, 20);
    resetLayout->setSpacing(10);

    auto *resetTitleLabel = new QLabel(
        "重置密码",
        resetPasswordDialog
    );

    resetTitleLabel->setObjectName("resetTitleLabel");
    resetTitleLabel->setAlignment(Qt::AlignCenter);

    auto *resetHintLabel = new QLabel(
        "请输入注册邮箱，获取邮箱验证码后设置新密码。",
        resetPasswordDialog
    );

    resetHintLabel->setObjectName("resetHintLabel");
    resetHintLabel->setWordWrap(true);

    auto *resetEmailInput = new QLineEdit(resetPasswordDialog);

    resetEmailInput->setObjectName("resetEmailInput");
    resetEmailInput->setPlaceholderText("注册邮箱");
    resetEmailInput->setFixedHeight(34);

    auto *resetCodeInput = new QLineEdit(resetPasswordDialog);

    resetCodeInput->setObjectName("resetCodeInput");
    resetCodeInput->setPlaceholderText("邮箱验证码");
    resetCodeInput->setFixedHeight(34);

    auto *resetSendCodeButton = new QPushButton(
        "发送验证码",
        resetPasswordDialog
    );

    resetSendCodeButton->setObjectName("resetSendCodeButton");
    resetSendCodeButton->setFixedHeight(34);
    resetSendCodeButton->setMinimumWidth(110);
    resetSendCodeButton->setCursor(Qt::PointingHandCursor);

    auto *resetCodeRow = new QHBoxLayout();

    resetCodeRow->setSpacing(8);
    resetCodeRow->addWidget(resetCodeInput, 1);
    resetCodeRow->addWidget(resetSendCodeButton);

    auto *resetNewPasswordInput = new QLineEdit(resetPasswordDialog);

    resetNewPasswordInput->setObjectName("resetNewPasswordInput");
    resetNewPasswordInput->setPlaceholderText("新密码（8~128 位）");
    resetNewPasswordInput->setEchoMode(QLineEdit::Password);
    resetNewPasswordInput->setFixedHeight(34);

    auto *resetConfirmPasswordInput = new QLineEdit(
        resetPasswordDialog
    );

    resetConfirmPasswordInput->setObjectName(
        "resetConfirmPasswordInput"
    );
    resetConfirmPasswordInput->setPlaceholderText("确认新密码");
    resetConfirmPasswordInput->setEchoMode(QLineEdit::Password);
    resetConfirmPasswordInput->setFixedHeight(34);

    auto *resetSubmitButton = new QPushButton(
        "重置密码",
        resetPasswordDialog
    );

    resetSubmitButton->setObjectName("resetSubmitButton");
    resetSubmitButton->setFixedHeight(34);
    resetSubmitButton->setCursor(Qt::PointingHandCursor);

    auto *resetCancelButton = new QPushButton(
        "取消",
        resetPasswordDialog
    );

    resetCancelButton->setObjectName("resetCancelButton");
    resetCancelButton->setFixedHeight(34);
    resetCancelButton->setCursor(Qt::PointingHandCursor);

    auto *resetButtonRow = new QHBoxLayout();

    resetButtonRow->setSpacing(8);
    resetButtonRow->addWidget(resetSubmitButton, 1);
    resetButtonRow->addWidget(resetCancelButton, 1);

    auto *resetStatusLabel = new QLabel("", resetPasswordDialog);

    resetStatusLabel->setObjectName("resetStatusLabel");
    resetStatusLabel->setWordWrap(true);

    resetLayout->addWidget(resetTitleLabel);
    resetLayout->addWidget(resetHintLabel);
    resetLayout->addWidget(resetEmailInput);
    resetLayout->addLayout(resetCodeRow);
    resetLayout->addWidget(resetNewPasswordInput);
    resetLayout->addWidget(resetConfirmPasswordInput);
    resetLayout->addLayout(resetButtonRow);
    resetLayout->addWidget(resetStatusLabel);

    resetPasswordDialog->hide();


    // --------------------------------------------------------
    // 3. 连接设置弹窗（原顶部连接面板）
    // --------------------------------------------------------

    buildConnectionDialog();


    // --------------------------------------------------------
    // 4. 左上角菜单
    // --------------------------------------------------------

    buildMainMenu();


    // --------------------------------------------------------
    // 5. 保存控件引用
    // --------------------------------------------------------

    m_ui.sendButton = sendButton;
    m_ui.userIdLabel = userIdLabel;
    m_ui.accountAvatarLabel = accountAvatarLabel;
    m_ui.phoneStatusLabel = phoneTitleLabel;
    m_ui.messageInput = messageInput;
    m_ui.engineStatusLabel = engineStatusLabel;
    m_ui.chatView = chatView;

    m_ui.attachButton = attachButton;
    m_ui.attachmentBar = attachmentBar;
    m_ui.attachmentScroll = attachmentScroll;

    m_ui.fileAttachmentBar = fileAttachmentBar;
    m_ui.fileAttachmentScroll = fileAttachmentScroll;
    m_ui.uploadProgressRow = uploadProgressRow;
    m_ui.uploadFileNameLabel = uploadFileNameLabel;
    m_ui.uploadProgressBar = uploadProgressBar;
    m_ui.uploadStatusLabel = uploadStatusLabel;
    m_ui.uploadCancelButton = uploadCancelButton;

    m_ui.newConversationButton = newConversationButton;
    m_ui.workOrderButton = workOrderButton;
    m_ui.mailboxButton = mailboxButton;
    m_ui.refreshHistoryButton = refreshHistoryButton;
    m_ui.saveConversationButton = saveConversationButton;
    m_ui.currentConversationLabel = currentConversationLabel;
    m_ui.conversationList = conversationList;

    m_ui.pages = pages;
    m_ui.authPage = authPage;
    m_ui.chatPage = chatPage;

    m_ui.savedAccountCombo = savedAccountCombo;
    m_ui.deleteSavedAccountButton = deleteSavedAccountButton;
    m_ui.rememberPasswordCheck = rememberPasswordCheck;

    m_ui.loginAccountInput = loginAccountInput;
    m_ui.loginPasswordInput = loginPasswordInput;
    m_ui.loginButton = loginButton;
    m_ui.forgotPasswordButton = forgotPasswordButton;

    m_ui.resetPasswordDialog = resetPasswordDialog;
    m_ui.resetEmailInput = resetEmailInput;
    m_ui.resetCodeInput = resetCodeInput;
    m_ui.resetSendCodeButton = resetSendCodeButton;
    m_ui.resetNewPasswordInput = resetNewPasswordInput;
    m_ui.resetConfirmPasswordInput = resetConfirmPasswordInput;
    m_ui.resetSubmitButton = resetSubmitButton;
    m_ui.resetCancelButton = resetCancelButton;
    m_ui.resetStatusLabel = resetStatusLabel;

    m_ui.registerEmailInput = registerEmailInput;
    m_ui.registerCodeInput = registerCodeInput;
    m_ui.sendCodeButton = sendCodeButton;
    m_ui.registerUsernameInput = registerUsernameInput;
    m_ui.registerPasswordInput = registerPasswordInput;
    m_ui.registerButton = registerButton;

    m_ui.authStatusLabel = authStatusLabel;

    m_ui.profileButton = profileButton;
    m_ui.logoutButton = logoutButton;

    m_ui.profileDialog = profileDialog;
    m_ui.profileAccountIdLabel = profileAccountIdLabel;
    m_ui.profileEmailLabel = profileEmailLabel;
    m_ui.profileUsernameInput = profileUsernameInput;
    m_ui.profileSaveButton = profileSaveButton;
    m_ui.profileOldPasswordInput = profileOldPasswordInput;
    m_ui.profileNewPasswordInput = profileNewPasswordInput;
    m_ui.profileChangePasswordButton = profileChangePasswordButton;
    m_ui.profileCloseButton = profileCloseButton;
    m_ui.profileStatusLabel = profileStatusLabel;

    // --------------------------------------------------------
    // 手机布局交互
    // --------------------------------------------------------

    QObject::connect(
        historyToggleButton,
        &QPushButton::clicked,
        this,
        [this]() { togglePhoneHistory(); }
    );

    QObject::connect(
        phoneMenuButton,
        &QToolButton::clicked,
        this,
        [this]() { showMainMenu(); }
    );

    // 点击历史会话后自动回到聊天区（手机模式）
    QObject::connect(
        conversationList,
        &QListWidget::itemClicked,
        this,
        [this](QListWidgetItem *) {
            if (m_layoutMode == LayoutMode::Phone &&
                m_phoneHistoryVisible) {
                showPhoneChatArea();
            }
        }
    );

    // 新建对话后自动回到聊天区（手机模式）
    QObject::connect(
        newConversationButton,
        &QPushButton::clicked,
        this,
        [this]() {
            if (m_layoutMode == LayoutMode::Phone &&
                m_phoneHistoryVisible) {
                showPhoneChatArea();
            }
        }
    );

    updateResponsiveLayout();
}


// ============================================================
// 连接设置弹窗
// ============================================================

void MainWindow::buildConnectionDialog()
{
    m_connectionDialog = new QDialog(this);
    m_connectionDialog->setObjectName("connectionDialog");
    m_connectionDialog->setWindowTitle("连接设置");
    m_connectionDialog->setModal(true);
    m_connectionDialog->setFixedWidth(460);

    auto *layout = new QVBoxLayout(m_connectionDialog);

    layout->setContentsMargins(22, 20, 22, 18);
    layout->setSpacing(12);

    auto *titleLabel = new QLabel("连接设置", m_connectionDialog);

    titleLabel->setObjectName("connectionTitleLabel");

    auto *skKeyInput = new QLineEdit(m_connectionDialog);

    skKeyInput->setObjectName("skKeyInput");
    skKeyInput->setPlaceholderText("请输入 sk-key");
    skKeyInput->setEchoMode(QLineEdit::Password);
    skKeyInput->setFixedHeight(34);

    auto *loadKeyButton = new QPushButton(
        "加载Key",
        m_connectionDialog
    );

    loadKeyButton->setObjectName("loadKeyButton");
    loadKeyButton->setFixedHeight(34);
    loadKeyButton->setMinimumWidth(80);
    loadKeyButton->setCursor(Qt::PointingHandCursor);
    loadKeyButton->setToolTip("从本地 .txt 文件加载 sk-key");

    auto *connectButton = new QPushButton(
        "连接",
        m_connectionDialog
    );

    connectButton->setObjectName("connectButton");
    connectButton->setFixedHeight(34);
    connectButton->setMinimumWidth(80);
    connectButton->setCursor(Qt::PointingHandCursor);
    connectButton->setEnabled(false);

    auto *disconnectButton = new QPushButton(
        "断开",
        m_connectionDialog
    );

    disconnectButton->setObjectName("disconnectButton");
    disconnectButton->setFixedHeight(34);
    disconnectButton->setMinimumWidth(80);
    disconnectButton->setCursor(Qt::PointingHandCursor);
    disconnectButton->setEnabled(false);

    auto *connectionStatusLabel = new QLabel(
        "未登录",
        m_connectionDialog
    );

    connectionStatusLabel->setObjectName("connectionStatusLabel");

    auto *dingtalkHintLabel = new QLabel(
        "钉钉身份（可选，连接时保存；留空使用引擎默认）",
        m_connectionDialog
    );

    dingtalkHintLabel->setObjectName("connectionHintLabel");

    auto *dingtalkUserIdLabel = new QLabel(
        "钉钉 userId",
        m_connectionDialog
    );

    dingtalkUserIdLabel->setObjectName("connectionFieldLabel");

    auto *dingtalkUserIdInput = new QLineEdit(
        m_connectionDialog
    );

    dingtalkUserIdInput->setObjectName("dingtalkUserIdInput");
    dingtalkUserIdInput->setPlaceholderText(
        "钉钉 userId（留空使用引擎默认）"
    );
    dingtalkUserIdInput->setFixedHeight(34);
    dingtalkUserIdInput->setClearButtonEnabled(true);

    auto *dingtalkDeptIdLabel = new QLabel(
        "部门 ID",
        m_connectionDialog
    );

    dingtalkDeptIdLabel->setObjectName("connectionFieldLabel");

    auto *dingtalkDeptIdInput = new QLineEdit(
        m_connectionDialog
    );

    dingtalkDeptIdInput->setObjectName("dingtalkDeptIdInput");
    dingtalkDeptIdInput->setPlaceholderText(
        "部门 ID（留空使用引擎默认）"
    );
    dingtalkDeptIdInput->setFixedHeight(34);
    dingtalkDeptIdInput->setClearButtonEnabled(true);
    dingtalkDeptIdInput->setValidator(
        new QIntValidator(
            0,
            2147483647,
            dingtalkDeptIdInput
        )
    );

    // 钉钉身份只能通过“钉钉登录绑定”获得，不再显示或允许填写手动默认值。
    dingtalkHintLabel->hide();
    dingtalkUserIdLabel->hide();
    dingtalkUserIdInput->hide();
    dingtalkDeptIdLabel->hide();
    dingtalkDeptIdInput->hide();

    auto *closeButton = new QPushButton(
        "关闭",
        m_connectionDialog
    );

    auto *dingtalkBindingLabel = new QLabel(
        "钉钉账号：未绑定",
        m_connectionDialog
    );
    dingtalkBindingLabel->setObjectName("dingtalkBindingLabel");

    auto *dingtalkLoginButton = new QPushButton(
        "通过钉钉登录绑定",
        m_connectionDialog
    );
    dingtalkLoginButton->setObjectName("dingtalkLoginButton");
    dingtalkLoginButton->setFixedHeight(32);
    dingtalkLoginButton->setCursor(Qt::PointingHandCursor);

    closeButton->setObjectName("connectionCloseButton");
    closeButton->setFixedHeight(32);
    closeButton->setCursor(Qt::PointingHandCursor);

    auto *grid = new QGridLayout();

    grid->setHorizontalSpacing(8);
    grid->setVerticalSpacing(10);

    grid->addWidget(skKeyInput, 0, 0, 1, 3);
    grid->addWidget(loadKeyButton, 1, 0);
    grid->addWidget(connectButton, 1, 1);
    grid->addWidget(disconnectButton, 1, 2);
    grid->addWidget(dingtalkBindingLabel, 2, 0, 1, 3);
    grid->addWidget(dingtalkLoginButton, 3, 0, 1, 3);
    grid->addWidget(connectionStatusLabel, 4, 0, 1, 3);

    layout->addWidget(titleLabel);
    layout->addLayout(grid);
    layout->addWidget(closeButton);

    QObject::connect(
        closeButton,
        &QPushButton::clicked,
        m_connectionDialog,
        &QDialog::hide
    );

    m_connectionDialog->hide();

    // 原连接面板控件保持同一对象，BackendController 的信号绑定不受影响。
    m_ui.skKeyInput = skKeyInput;
    m_ui.dingtalkUserIdInput = dingtalkUserIdInput;
    m_ui.dingtalkDeptIdInput = dingtalkDeptIdInput;
    m_ui.loadKeyButton = loadKeyButton;
    m_ui.connectButton = connectButton;
    m_ui.disconnectButton = disconnectButton;
    m_ui.connectionStatusLabel = connectionStatusLabel;
    m_ui.connectionDialog = m_connectionDialog;
    m_ui.dingtalkBindingLabel = dingtalkBindingLabel;
    m_ui.dingtalkLoginButton = dingtalkLoginButton;
}


// ============================================================
// 左上角菜单
// ============================================================

void MainWindow::buildMainMenu()
{
    m_mainMenu = new QMenu(this);

    auto *connectionAction = m_mainMenu->addAction("连接设置…");

    QObject::connect(
        connectionAction,
        &QAction::triggered,
        this,
        [this]() { openConnectionDialog(); }
    );

    auto *themeMenu = m_mainMenu->addMenu("界面主题");

    m_themeActionGroup = new QActionGroup(this);
    m_themeActionGroup->setExclusive(true);

    auto *nightAction = themeMenu->addAction("暗夜");

    nightAction->setCheckable(true);
    nightAction->setChecked(currentTheme() == AppTheme::Night);
    m_themeActionGroup->addAction(nightAction);
    m_ui.themeNightAction = nightAction;

    auto *dayAction = themeMenu->addAction("白昼");

    dayAction->setCheckable(true);
    dayAction->setChecked(currentTheme() == AppTheme::Day);
    m_themeActionGroup->addAction(dayAction);
    m_ui.themeDayAction = dayAction;

    m_mainMenu->addSeparator();

    auto *refreshAction = m_mainMenu->addAction("刷新历史");

    QObject::connect(
        refreshAction,
        &QAction::triggered,
        this,
        [this]() {
            if (m_ui.refreshHistoryButton) {
                m_ui.refreshHistoryButton->click();
            }
        }
    );

    if (m_menuButton) {
        m_menuButton->setMenu(m_mainMenu);
        m_menuButton->setPopupMode(QToolButton::InstantPopup);
    }
}


void MainWindow::openConnectionDialog()
{
    if (!m_connectionDialog) {
        return;
    }

    m_connectionDialog->show();
    m_connectionDialog->raise();
    m_connectionDialog->activateWindow();

    if (m_ui.skKeyInput) {
        m_ui.skKeyInput->setFocus();
    }
}


void MainWindow::showMainMenu()
{
    if (!m_mainMenu || !m_phoneMenuButton) {
        return;
    }

    m_mainMenu->popup(
        m_phoneMenuButton->mapToGlobal(
            QPoint(0, m_phoneMenuButton->height() + 4)
        )
    );
}


void MainWindow::resizeEvent(QResizeEvent *event)
{
    QMainWindow::resizeEvent(event);
    updateResponsiveLayout();
}


void MainWindow::showPhoneChatArea()
{
    if (m_layoutMode != LayoutMode::Phone) {
        return;
    }

    m_phoneHistoryVisible = false;

    if (m_historyPanel) {
        m_historyPanel->hide();
    }

    if (m_homeCanvas) {
        m_homeCanvas->show();
    }

    if (m_mainLayout) {
        m_mainLayout->setStretch(0, 0);
        m_mainLayout->setStretch(1, 1);
    }

    updateChatTopBar();
}


void MainWindow::showPhoneHistoryArea()
{
    if (m_layoutMode != LayoutMode::Phone) {
        return;
    }

    m_phoneHistoryVisible = true;

    if (m_homeCanvas) {
        m_homeCanvas->hide();
    }

    if (m_historyPanel) {
        m_historyPanel->setMinimumWidth(0);
        m_historyPanel->setMaximumWidth(QWIDGETSIZE_MAX);
        m_historyPanel->setMinimumHeight(0);
        m_historyPanel->setMaximumHeight(QWIDGETSIZE_MAX);
        m_historyPanel->show();
    }

    if (m_mainLayout) {
        m_mainLayout->setStretch(0, 1);
        m_mainLayout->setStretch(1, 0);
    }

    updateChatTopBar();
}


void MainWindow::togglePhoneHistory()
{
    if (m_layoutMode != LayoutMode::Phone) {
        return;
    }

    if (m_phoneHistoryVisible) {
        showPhoneChatArea();
    } else {
        showPhoneHistoryArea();
    }
}


void MainWindow::updateChatTopBar()
{
    if (m_historyToggleButton) {
        m_historyToggleButton->setText(
            m_phoneHistoryVisible ? "返回" : "历史"
        );
    }
}


void MainWindow::applyLayoutMode(LayoutMode mode)
{
    const bool phone = (mode == LayoutMode::Phone);
    const bool compact = (mode == LayoutMode::Compact);

    m_layoutMode = mode;

    // 根布局边距
    if (m_rootLayout) {
        const int margin = phone ? 6 : (compact ? 8 : 14);

        m_rootLayout->setContentsMargins(
            margin, margin, margin, margin
        );
        m_rootLayout->setSpacing(
            phone ? 6 : (compact ? 8 : 12)
        );
    }

    // 手机顶栏只在手机模式显示
    if (m_chatTopBar) {
        m_chatTopBar->setVisible(phone);
    }

    // 主区域始终左右排列；手机通过隐藏其中一侧实现全屏切换
    if (m_mainLayout) {
        m_mainLayout->setDirection(QBoxLayout::LeftToRight);
        m_mainLayout->setSpacing(
            phone ? 8 : (compact ? 14 : 20)
        );
    }

    if (m_historyPanel) {
        if (phone) {
            // 手机：取消固定宽度，历史页全屏显示
            m_historyPanel->setMinimumWidth(0);
            m_historyPanel->setMaximumWidth(QWIDGETSIZE_MAX);
            m_historyPanel->setMinimumHeight(0);
            m_historyPanel->setMaximumHeight(QWIDGETSIZE_MAX);
        } else {
            m_historyPanel->setMinimumHeight(0);
            m_historyPanel->setMaximumHeight(QWIDGETSIZE_MAX);
            m_historyPanel->setFixedWidth(
                mode == LayoutMode::Desktop ? 280 : 240
            );
        }
    }

    if (phone) {
        // 手机：默认聊天区，历史栏隐藏
        m_phoneHistoryVisible = false;

        if (m_historyPanel) {
            m_historyPanel->hide();
        }

        if (m_homeCanvas) {
            m_homeCanvas->show();
        }

        if (m_mainLayout) {
            m_mainLayout->setStretch(0, 0);
            m_mainLayout->setStretch(1, 1);
        }
    } else {
        // 桌面/紧凑：侧栏常驻左侧
        m_phoneHistoryVisible = false;

        if (m_historyPanel) {
            m_historyPanel->show();
        }

        if (m_homeCanvas) {
            m_homeCanvas->show();
        }

        if (m_mainLayout) {
            m_mainLayout->setStretch(0, 0);
            m_mainLayout->setStretch(1, 1);
        }
    }

    // 聊天区边距
    if (m_homeLayout) {
        const int side = phone ? 8 : (compact ? 12 : 28);
        const int top = phone ? 8 : (compact ? 12 : 28);
        const int bottom = phone ? 6 : (compact ? 10 : 24);

        m_homeLayout->setContentsMargins(side, top, side, bottom);
        m_homeLayout->setSpacing(
            phone ? 8 : (compact ? 10 : 14)
        );
    }

    // 输入区：手机上更紧凑
    if (m_composerLayout) {
        if (phone) {
            m_composerLayout->setContentsMargins(10, 8, 10, 8);
            m_composerLayout->setSpacing(8);
        } else if (compact) {
            m_composerLayout->setContentsMargins(14, 10, 14, 10);
            m_composerLayout->setSpacing(10);
        } else {
            m_composerLayout->setContentsMargins(16, 12, 16, 12);
            m_composerLayout->setSpacing(10);
        }
    }

    // 桌面保持居中；手机/紧凑模式让输入面板占满宽度，
    // 避免窄屏两侧留下过多空白。
    if (m_composerRow) {
        const bool wideComposer = (mode != LayoutMode::Desktop);

        m_composerRow->setStretch(0, wideComposer ? 0 : 1);
        m_composerRow->setStretch(1, wideComposer ? 1 : 0);
        m_composerRow->setStretch(2, wideComposer ? 0 : 1);
    }

    if (m_messageInput) {
        m_messageInput->setFixedHeight(
            phone ? 60 : (compact ? 70 : 82)
        );
    }

    if (m_ui.sendButton) {
        m_ui.sendButton->setFixedHeight(phone ? 40 : 36);
    }

    if (m_ui.attachButton) {
        const int size = phone ? 40 : 36;
        m_ui.attachButton->setFixedSize(size, size);
    }

    // 登录卡片：桌面限制宽度，窄屏允许铺满
    if (m_authCard) {
        m_authCard->setMaximumWidth(
            mode == LayoutMode::Desktop ? 470 : QWIDGETSIZE_MAX
        );
    }

    updateChatTopBar();
}


void MainWindow::updateResponsiveLayout()
{
    // 构造过程中 resizeEvent 可能先于控件引用赋值触发
    if (!m_ui.skKeyInput) {
        return;
    }

    // 个人信息 / 重置密码弹窗宽度跟随屏幕，避免固定 420 在手机上被裁切
    if (m_profileDialog || m_resetPasswordDialog) {
        int screenWidth = width();

        if (QScreen *screen = QGuiApplication::primaryScreen()) {
            screenWidth = screen->availableGeometry().width();
        }

        const int dialogWidth = qMax(
            300,
            qMin(420, screenWidth - 32)
        );

        if (m_profileDialog) {
            m_profileDialog->setFixedWidth(dialogWidth);
        }

        if (m_resetPasswordDialog) {
            m_resetPasswordDialog->setFixedWidth(dialogWidth);
        }
    }

    const bool isAndroid = QGuiApplication::platformName()
        .contains(QStringLiteral("android"), Qt::CaseInsensitive);

    const bool phone =
        width() < 600 ||
        height() < 480 ||
        (isAndroid && width() < 700);

    LayoutMode mode = LayoutMode::Desktop;

    if (phone) {
        mode = LayoutMode::Phone;
    } else if (width() < 900 || height() < 600) {
        mode = LayoutMode::Compact;
    }

    if (m_layoutApplied && mode == m_layoutMode) {
        return;
    }

    m_layoutApplied = true;
    applyLayoutMode(mode);
}


BackendUiRefs MainWindow::uiRefs() const
{
    return m_ui;
}
