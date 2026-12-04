
#include "main_window.h"

#include <QAbstractItemView>
#include <QBoxLayout>
#include <QDialog>
#include <QGridLayout>
#include <QGuiApplication>
#include <QHBoxLayout>
#include <QLabel>
#include <QLayout>
#include <QLineEdit>
#include <QListWidget>
#include <QPlainTextEdit>
#include <QPushButton>
#include <QResizeEvent>
#include <QScreen>
#include <QSizePolicy>
#include <QStackedWidget>
#include <QTabWidget>
#include <QTextEdit>
#include <QVBoxLayout>
#include <QWidget>


// ============================================================
// 主窗口：只负责搭建界面，不处理业务逻辑
// ============================================================

MainWindow::MainWindow(QWidget *parent)
    : QMainWindow(parent)
{
    setObjectName("mainWindow");
    setWindowTitle("Agent Harness V1.0");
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
    // 1. 标题栏
    // --------------------------------------------------------

    auto *titleBar = new QWidget(rootSurface);

    titleBar->setObjectName("titleBar");
    titleBar->setAttribute(Qt::WA_StyledBackground, true);
    titleBar->setFixedHeight(48);

    auto *titleBarLayout = new QHBoxLayout(titleBar);

    titleBarLayout->setContentsMargins(4, 0, 4, 0);
    titleBarLayout->setSpacing(10);

    auto *titleLabel = new QLabel(
        "Agent Harness V1.0",
        titleBar
    );

    titleLabel->setObjectName("appTitleLabel");

    titleBarLayout->addStretch(1);
    titleBarLayout->addWidget(titleLabel);
    titleBarLayout->addStretch(1);

    rootLayout->addWidget(titleBar);


    // --------------------------------------------------------
    // 2. 连接面板
    // --------------------------------------------------------

    auto *connectionPanel = new QWidget(rootSurface);

    connectionPanel->setObjectName("connectionPanel");
    connectionPanel->setAttribute(
        Qt::WA_StyledBackground,
        true
    );

    auto *connectionLayout =
        new QGridLayout(connectionPanel);

    m_connectionLayout = connectionLayout;

    connectionLayout->setContentsMargins(10, 8, 10, 8);
    connectionLayout->setHorizontalSpacing(10);
    connectionLayout->setVerticalSpacing(8);

    auto *skKeyInput = new QLineEdit(connectionPanel);

    skKeyInput->setObjectName("skKeyInput");
    skKeyInput->setPlaceholderText("请输入 sk-key");
    skKeyInput->setEchoMode(QLineEdit::Password);
    skKeyInput->setFixedHeight(34);
    skKeyInput->setMinimumWidth(0);
    skKeyInput->setSizePolicy(
        QSizePolicy::Expanding,
        QSizePolicy::Fixed
    );

    auto *connectButton = new QPushButton(
        "连接",
        connectionPanel
    );

    connectButton->setObjectName("connectButton");
    connectButton->setFixedHeight(34);
    connectButton->setMinimumWidth(80);
    connectButton->setCursor(Qt::PointingHandCursor);
    connectButton->setEnabled(false);

    auto *disconnectButton = new QPushButton(
        "断开",
        connectionPanel
    );

    disconnectButton->setObjectName("disconnectButton");
    disconnectButton->setFixedHeight(34);
    disconnectButton->setMinimumWidth(80);
    disconnectButton->setCursor(Qt::PointingHandCursor);
    disconnectButton->setEnabled(false);

    auto *profileButton = new QPushButton(
        "个人信息",
        connectionPanel
    );

    profileButton->setObjectName("profileButton");
    profileButton->setFixedHeight(34);
    profileButton->setMinimumWidth(80);
    profileButton->setCursor(Qt::PointingHandCursor);
    profileButton->setEnabled(false);

    auto *logoutButton = new QPushButton(
        "切换账号",
        connectionPanel
    );

    logoutButton->setObjectName("logoutButton");
    logoutButton->setFixedHeight(34);
    logoutButton->setMinimumWidth(80);
    logoutButton->setCursor(Qt::PointingHandCursor);
    logoutButton->setEnabled(false);

    auto *userIdLabel = new QLabel(
        "未登录",
        connectionPanel
    );

    userIdLabel->setObjectName("userIdLabel");

    // 具体排列由 updateResponsiveLayout() 根据窗口宽度决定


    // --------------------------------------------------------
    // 3. 主区域：左侧历史栏 + 右侧对话区
    // --------------------------------------------------------

    auto *mainArea = new QWidget(rootSurface);

    mainArea->setObjectName("mainArea");
    mainArea->setAttribute(Qt::WA_StyledBackground, true);

    auto *mainLayout = new QHBoxLayout(mainArea);

    m_mainLayout = mainLayout;

    mainLayout->setContentsMargins(0, 0, 0, 0);
    mainLayout->setSpacing(12);


    // --------------------------------------------------------
    // 3.1 左侧历史会话栏
    // --------------------------------------------------------

    auto *historyPanel = new QWidget(mainArea);

    historyPanel->setObjectName("historyPanel");
    historyPanel->setAttribute(Qt::WA_StyledBackground, true);
    historyPanel->setFixedWidth(240);

    m_historyPanel = historyPanel;

    auto *historyLayout = new QVBoxLayout(historyPanel);

    historyLayout->setContentsMargins(10, 12, 10, 12);
    historyLayout->setSpacing(8);

    auto *historyTitleLabel = new QLabel(
        "历史对话",
        historyPanel
    );

    historyTitleLabel->setObjectName("historyTitleLabel");

    auto *newConversationButton = new QPushButton(
        "＋ 新建对话",
        historyPanel
    );

    newConversationButton->setObjectName("newConversationButton");
    newConversationButton->setFixedHeight(36);
    newConversationButton->setCursor(Qt::PointingHandCursor);
    newConversationButton->setEnabled(false);

    auto *historyButtonRow = new QHBoxLayout();

    historyButtonRow->setSpacing(8);

    auto *refreshHistoryButton = new QPushButton(
        "刷新",
        historyPanel
    );

    refreshHistoryButton->setObjectName("refreshHistoryButton");
    refreshHistoryButton->setFixedHeight(30);
    refreshHistoryButton->setCursor(Qt::PointingHandCursor);
    refreshHistoryButton->setEnabled(false);

    auto *saveConversationButton = new QPushButton(
        "保存",
        historyPanel
    );

    saveConversationButton->setObjectName("saveConversationButton");
    saveConversationButton->setFixedHeight(30);
    saveConversationButton->setCursor(Qt::PointingHandCursor);
    saveConversationButton->setEnabled(false);

    historyButtonRow->addWidget(refreshHistoryButton);
    historyButtonRow->addWidget(saveConversationButton);

    auto *currentConversationLabel = new QLabel(
        "当前：未连接",
        historyPanel
    );

    currentConversationLabel->setObjectName(
        "currentConversationLabel"
    );
    currentConversationLabel->setWordWrap(false);

    auto *conversationList = new QListWidget(historyPanel);

    conversationList->setObjectName("conversationList");
    conversationList->setSelectionMode(
        QAbstractItemView::SingleSelection
    );
    conversationList->setHorizontalScrollBarPolicy(
        Qt::ScrollBarAlwaysOff
    );
    conversationList->setWordWrap(true);
    conversationList->setEnabled(false);

    historyLayout->addWidget(historyTitleLabel);
    historyLayout->addWidget(newConversationButton);
    historyLayout->addLayout(historyButtonRow);
    historyLayout->addWidget(currentConversationLabel);
    historyLayout->addWidget(conversationList, 1);

    mainLayout->addWidget(historyPanel);


    // --------------------------------------------------------
    // 4. 对话区域
    // --------------------------------------------------------

    auto *homeCanvas = new QWidget(mainArea);

    homeCanvas->setObjectName("homeCanvas");
    homeCanvas->setAttribute(Qt::WA_StyledBackground, true);

    auto *homeLayout = new QVBoxLayout(homeCanvas);

    m_homeLayout = homeLayout;

    homeLayout->setContentsMargins(28, 28, 28, 24);
    homeLayout->setSpacing(14);

    auto *chatView = new QTextEdit(homeCanvas);

    chatView->setObjectName("chatView");
    chatView->setReadOnly(true);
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

    composerLayout->setContentsMargins(16, 12, 16, 12);
    composerLayout->setSpacing(10);

    auto *attachmentBar = new QWidget(composerPanel);

    attachmentBar->setObjectName("attachmentBar");
    attachmentBar->setAttribute(Qt::WA_StyledBackground, true);
    attachmentBar->hide();

    auto *attachmentLayout = new QHBoxLayout(attachmentBar);

    attachmentLayout->setContentsMargins(0, 0, 0, 0);
    attachmentLayout->setSpacing(8);

    composerLayout->addWidget(attachmentBar);

    auto *messageInput = new QPlainTextEdit(composerPanel);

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
    attachButton->setToolTip("添加图片");

    buttonLayout->addWidget(attachButton);

    auto *sendButton = new QPushButton(
        "发送",
        composerPanel
    );

    sendButton->setObjectName("sendButton");
    sendButton->setCursor(Qt::PointingHandCursor);
    sendButton->setMinimumWidth(88);
    sendButton->setFixedHeight(36);
    sendButton->setEnabled(false);

    buttonLayout->addWidget(sendButton);

    composerLayout->addLayout(buttonLayout);

    auto *composerRow = new QHBoxLayout();

    composerRow->addStretch(1);
    composerRow->addWidget(composerPanel);
    composerRow->addStretch(1);

    homeLayout->addLayout(composerRow);
    homeLayout->setStretch(0, 1);

    mainLayout->addWidget(homeCanvas, 1);


    // --------------------------------------------------------
    // 5. 登录 / 注册页与聊天页切换
    // --------------------------------------------------------

    auto *pages = new QStackedWidget(rootSurface);

    pages->setObjectName("pages");

    auto *authPage = new QWidget(pages);

    authPage->setObjectName("authPage");
    authPage->setAttribute(Qt::WA_StyledBackground, true);

    auto *authPageLayout = new QVBoxLayout(authPage);

    authPageLayout->setContentsMargins(0, 0, 0, 0);
    authPageLayout->addStretch(1);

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

    auto *loginAccountInput = new QLineEdit(loginTab);

    loginAccountInput->setObjectName("loginAccountInput");
    loginAccountInput->setPlaceholderText("邮箱或用户名");
    loginAccountInput->setFixedHeight(36);

    auto *loginPasswordInput = new QLineEdit(loginTab);

    loginPasswordInput->setObjectName("loginPasswordInput");
    loginPasswordInput->setPlaceholderText("密码");
    loginPasswordInput->setEchoMode(QLineEdit::Password);
    loginPasswordInput->setFixedHeight(36);

    auto *loginButton = new QPushButton("登录", loginTab);

    loginButton->setObjectName("loginButton");
    loginButton->setFixedHeight(36);
    loginButton->setCursor(Qt::PointingHandCursor);

    loginLayout->addWidget(loginAccountInput);
    loginLayout->addWidget(loginPasswordInput);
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

    // 聊天页
    auto *chatPage = new QWidget(pages);

    chatPage->setObjectName("chatPage");

    auto *chatLayout = new QVBoxLayout(chatPage);

    chatLayout->setContentsMargins(0, 0, 0, 0);
    chatLayout->setSpacing(12);
    chatLayout->addWidget(connectionPanel);
    chatLayout->addWidget(mainArea, 1);

    pages->addWidget(authPage);
    pages->addWidget(chatPage);
    pages->setCurrentWidget(authPage);

    rootLayout->addWidget(pages);
    rootLayout->setStretch(1, 1);

    setCentralWidget(rootSurface);


    // --------------------------------------------------------
    // 6. 个人信息弹窗
    // --------------------------------------------------------

    auto *profileDialog = new QDialog(this);

    profileDialog->setObjectName("profileDialog");
    profileDialog->setWindowTitle("个人信息");
    profileDialog->setModal(true);
    profileDialog->setFixedWidth(420);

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
    // 7. 保存控件引用
    // --------------------------------------------------------

    m_ui.skKeyInput = skKeyInput;
    m_ui.connectButton = connectButton;
    m_ui.disconnectButton = disconnectButton;
    m_ui.sendButton = sendButton;
    m_ui.userIdLabel = userIdLabel;
    m_ui.messageInput = messageInput;
    m_ui.chatView = chatView;

    m_ui.attachButton = attachButton;
    m_ui.attachmentBar = attachmentBar;

    m_ui.newConversationButton = newConversationButton;
    m_ui.refreshHistoryButton = refreshHistoryButton;
    m_ui.saveConversationButton = saveConversationButton;
    m_ui.currentConversationLabel = currentConversationLabel;
    m_ui.conversationList = conversationList;

    m_ui.pages = pages;
    m_ui.authPage = authPage;
    m_ui.chatPage = chatPage;

    m_ui.loginAccountInput = loginAccountInput;
    m_ui.loginPasswordInput = loginPasswordInput;
    m_ui.loginButton = loginButton;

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

    updateResponsiveLayout();
}


void MainWindow::resizeEvent(QResizeEvent *event)
{
    QMainWindow::resizeEvent(event);
    updateResponsiveLayout();
}


void MainWindow::applyConnectionLayout(bool compact)
{
    if (!m_connectionLayout) {
        return;
    }

    while (QLayoutItem *item = m_connectionLayout->takeAt(0)) {
        delete item;
    }

    for (int column = 0; column < 6; ++column) {
        m_connectionLayout->setColumnStretch(column, 0);
    }

    if (compact) {
        m_connectionLayout->addWidget(
            m_ui.skKeyInput,
            0,
            0,
            1,
            3
        );
        m_connectionLayout->addWidget(
            m_ui.connectButton,
            1,
            0
        );
        m_connectionLayout->addWidget(
            m_ui.disconnectButton,
            1,
            1
        );
        m_connectionLayout->addWidget(
            m_ui.profileButton,
            1,
            2
        );
        m_connectionLayout->addWidget(
            m_ui.logoutButton,
            2,
            0
        );
        m_connectionLayout->addWidget(
            m_ui.userIdLabel,
            2,
            1,
            1,
            2
        );

        for (int column = 0; column < 3; ++column) {
            m_connectionLayout->setColumnStretch(column, 1);
        }

        return;
    }

    m_connectionLayout->addWidget(m_ui.skKeyInput, 0, 0);
    m_connectionLayout->addWidget(m_ui.connectButton, 0, 1);
    m_connectionLayout->addWidget(
        m_ui.disconnectButton,
        0,
        2
    );
    m_connectionLayout->addWidget(m_ui.profileButton, 0, 3);
    m_connectionLayout->addWidget(m_ui.logoutButton, 0, 4);
    m_connectionLayout->addWidget(m_ui.userIdLabel, 0, 5);
    m_connectionLayout->setColumnStretch(0, 1);
}


void MainWindow::updateResponsiveLayout()
{
    // 构造过程中 resizeEvent 可能先于控件引用赋值触发
    if (!m_ui.skKeyInput) {
        return;
    }

    const bool compact = width() < 760;

    if (m_layoutApplied && compact == m_compact) {
        return;
    }

    m_compact = compact;
    m_layoutApplied = true;

    applyConnectionLayout(compact);

    if (m_mainLayout) {
        m_mainLayout->setDirection(
            compact
                ? QBoxLayout::TopToBottom
                : QBoxLayout::LeftToRight
        );
        m_mainLayout->setSpacing(compact ? 8 : 12);
    }

    if (m_rootLayout) {
        m_rootLayout->setContentsMargins(
            compact ? 8 : 14,
            compact ? 8 : 14,
            compact ? 8 : 14,
            compact ? 8 : 14
        );
        m_rootLayout->setSpacing(compact ? 8 : 12);
    }

    if (m_homeLayout) {
        m_homeLayout->setContentsMargins(
            compact ? 12 : 28,
            compact ? 12 : 28,
            compact ? 12 : 28,
            compact ? 10 : 24
        );
        m_homeLayout->setSpacing(compact ? 10 : 14);
    }

    if (m_historyPanel) {
        if (compact) {
            m_historyPanel->setMinimumWidth(0);
            m_historyPanel->setMaximumWidth(QWIDGETSIZE_MAX);
            m_historyPanel->setFixedHeight(150);
        } else {
            m_historyPanel->setMinimumHeight(0);
            m_historyPanel->setMaximumHeight(QWIDGETSIZE_MAX);
            m_historyPanel->setFixedWidth(240);
        }
    }

    if (m_authCard) {
        m_authCard->setMaximumWidth(
            compact ? QWIDGETSIZE_MAX : 470
        );
    }
}


BackendUiRefs MainWindow::uiRefs() const
{
    return m_ui;
}
