
#include "main_window.h"

#include <QHBoxLayout>
#include <QLabel>
#include <QLineEdit>
#include <QPlainTextEdit>
#include <QPushButton>
#include <QSizePolicy>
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
    resize(1280, 800);
    setMinimumSize(900, 600);

    auto *rootSurface = new QWidget(this);

    rootSurface->setObjectName("rootSurface");
    rootSurface->setAttribute(Qt::WA_StyledBackground, true);

    auto *rootLayout = new QVBoxLayout(rootSurface);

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
        new QHBoxLayout(connectionPanel);

    connectionLayout->setContentsMargins(10, 8, 10, 8);
    connectionLayout->setSpacing(10);

    auto *skKeyInput = new QLineEdit(connectionPanel);

    skKeyInput->setObjectName("skKeyInput");
    skKeyInput->setPlaceholderText("请输入 sk-key");
    skKeyInput->setEchoMode(QLineEdit::Password);
    skKeyInput->setFixedHeight(34);
    skKeyInput->setMinimumWidth(320);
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

    auto *disconnectButton = new QPushButton(
        "断开",
        connectionPanel
    );

    disconnectButton->setObjectName("disconnectButton");
    disconnectButton->setFixedHeight(34);
    disconnectButton->setMinimumWidth(80);
    disconnectButton->setCursor(Qt::PointingHandCursor);
    disconnectButton->setEnabled(false);

    auto *userIdLabel = new QLabel(
        "未连接",
        connectionPanel
    );

    userIdLabel->setObjectName("userIdLabel");

    connectionLayout->addWidget(skKeyInput);
    connectionLayout->addWidget(connectButton);
    connectionLayout->addWidget(disconnectButton);
    connectionLayout->addStretch(1);
    connectionLayout->addWidget(userIdLabel);

    rootLayout->addWidget(connectionPanel);


    // --------------------------------------------------------
    // 3. 对话区域
    // --------------------------------------------------------

    auto *homeCanvas = new QWidget(rootSurface);

    homeCanvas->setObjectName("homeCanvas");
    homeCanvas->setAttribute(Qt::WA_StyledBackground, true);

    auto *homeLayout = new QVBoxLayout(homeCanvas);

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

    rootLayout->addWidget(homeCanvas);
    rootLayout->setStretch(2, 1);

    setCentralWidget(rootSurface);


    // --------------------------------------------------------
    // 4. 保存控件引用
    // --------------------------------------------------------

    m_ui.skKeyInput = skKeyInput;
    m_ui.connectButton = connectButton;
    m_ui.disconnectButton = disconnectButton;
    m_ui.sendButton = sendButton;
    m_ui.userIdLabel = userIdLabel;
    m_ui.messageInput = messageInput;
    m_ui.chatView = chatView;
}


BackendUiRefs MainWindow::uiRefs() const
{
    return m_ui;
}
