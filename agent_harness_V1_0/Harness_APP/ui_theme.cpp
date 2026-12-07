
#include "ui_theme.h"

#include <QApplication>
#include <QColor>
#include <QFont>
#include <QPalette>
#include <QStyleFactory>


// ============================================================
// 初始化应用程序深色主题
// ============================================================

void applyDarkTheme(QApplication &app)
{
    // --------------------------------------------------------
    // 1. 设置 Qt Fusion 风格
    // --------------------------------------------------------

    app.setStyle(QStyleFactory::create("Fusion"));


    // --------------------------------------------------------
    // 2. 设置调色板
    // --------------------------------------------------------

    QPalette palette;

    palette.setColor(QPalette::Window, QColor("#0B1016"));
    palette.setColor(QPalette::WindowText, QColor("#E6EDF3"));
    palette.setColor(QPalette::Base, QColor("#111923"));
    palette.setColor(QPalette::AlternateBase, QColor("#17212C"));
    palette.setColor(QPalette::ToolTipBase, QColor("#18232E"));
    palette.setColor(QPalette::ToolTipText, QColor("#E6EDF3"));
    palette.setColor(QPalette::Text, QColor("#DCE5EE"));
    palette.setColor(QPalette::Button, QColor("#1A2632"));
    palette.setColor(QPalette::ButtonText, QColor("#E6EDF3"));
    palette.setColor(QPalette::BrightText, QColor("#FF6B7A"));
    palette.setColor(QPalette::Highlight, QColor("#54CDB7"));
    palette.setColor(QPalette::HighlightedText, QColor("#071411"));
    palette.setColor(QPalette::Link, QColor("#69D8C4"));
    palette.setColor(QPalette::PlaceholderText, QColor("#778595"));

    app.setPalette(palette);


    // --------------------------------------------------------
    // 3. 设置全局字体
    // --------------------------------------------------------

    QFont appFont("Segoe UI");

    appFont.setPointSize(10);

    app.setFont(appFont);


    // --------------------------------------------------------
    // 4. 设置全局 QSS 样式表
    // --------------------------------------------------------

    app.setStyleSheet(R"(
        QToolTip {
            color: #E6EDF3;
            background-color: #18232E;
            border: 1px solid #344454;
            padding: 5px 8px;
            border-radius: 6px;
        }

        QMainWindow#mainWindow,
        QWidget#rootSurface {
            background-color: #0B1016;
        }

        QWidget#titleBar {
            background-color: transparent;
        }

        QLabel#appTitleLabel {
            color: #E6EDF3;
            background-color: transparent;
            font-size: 16px;
            font-weight: 600;
        }

        /* 手机顶栏：历史 / 标题 / 设置 */
        QWidget#chatTopBar {
            background-color: transparent;
        }

        QLabel#phoneTitleLabel {
            color: #E6EDF3;
            background-color: transparent;
            font-size: 13px;
            font-weight: 600;
        }

        QPushButton#phoneHistoryButton,
        QPushButton#phoneSettingsButton {
            color: #DCE5EE;
            background-color: #1A2632;
            border: 1px solid #344454;
            border-radius: 6px;
            padding: 2px 10px;
            font-size: 12px;
        }

        QPushButton#phoneHistoryButton:hover,
        QPushButton#phoneSettingsButton:hover {
            background-color: #223142;
        }

        QPushButton#phoneHistoryButton:pressed,
        QPushButton#phoneSettingsButton:pressed {
            background-color: #17212C;
        }

        QWidget#connectionPanel {
            background-color: #111923;
            border: 1px solid #344454;
            border-radius: 12px;
        }

        QLineEdit#skKeyInput {
            color: #DCE5EE;
            background-color: #0B1016;
            border: 1px solid #344454;
            border-radius: 8px;
            padding: 6px 10px;
            font-size: 13px;
            selection-background-color: #276B60;
        }

        QPushButton#connectButton,
        QPushButton#disconnectButton {
            color: #071411;
            background-color: #54CDB7;
            border: none;
            border-radius: 8px;
            padding: 6px 18px;
            font-weight: 600;
        }

        QPushButton#disconnectButton {
            color: #E6EDF3;
            background-color: #344454;
        }

        QPushButton#connectButton:hover,
        QPushButton#disconnectButton:hover {
            background-color: #69D8C4;
        }

        QPushButton#connectButton:disabled,
        QPushButton#disconnectButton:disabled {
            color: #718078;
            background-color: #293B3A;
        }

        QPushButton#profileButton,
        QPushButton#logoutButton,
        QPushButton#loadKeyButton {
            color: #DCE5EE;
            background-color: #1A2632;
            border: 1px solid #344454;
            border-radius: 8px;
            padding: 6px 12px;
        }

        QPushButton#profileButton:hover,
        QPushButton#logoutButton:hover,
        QPushButton#loadKeyButton:hover {
            background-color: #223142;
        }

        QPushButton#profileButton:disabled,
        QPushButton#logoutButton:disabled,
        QPushButton#loadKeyButton:disabled {
            color: #718078;
            background-color: #17212C;
        }

        QLabel#userIdLabel {
            color: #69D8C4;
            background-color: transparent;
        }

        QStackedWidget#pages,
        QWidget#authPage,
        QWidget#chatPage {
            background-color: transparent;
        }

        QWidget#authCard {
            background-color: #111923;
            border: 1px solid #344454;
            border-radius: 16px;
        }

        QLabel#authTitleLabel {
            color: #E6EDF3;
            background-color: transparent;
            font-size: 18px;
            font-weight: 600;
        }

        QTabWidget#authTabs::pane {
            border: none;
            background-color: transparent;
        }

        QTabBar::tab {
            color: #9FB0C0;
            background-color: transparent;
            border: none;
            padding: 8px 20px;
            font-size: 13px;
        }

        QTabBar::tab:selected {
            color: #69D8C4;
            border-bottom: 2px solid #54CDB7;
        }

        QLineEdit#loginAccountInput,
        QLineEdit#loginPasswordInput,
        QLineEdit#registerEmailInput,
        QLineEdit#registerCodeInput,
        QLineEdit#registerUsernameInput,
        QLineEdit#registerPasswordInput,
        QLineEdit#profileUsernameInput,
        QLineEdit#profileOldPasswordInput,
        QLineEdit#profileNewPasswordInput {
            color: #DCE5EE;
            background-color: #0B1016;
            border: 1px solid #344454;
            border-radius: 8px;
            padding: 6px 10px;
            font-size: 13px;
            selection-background-color: #276B60;
        }

        QPushButton#loginButton,
        QPushButton#registerButton,
        QPushButton#profileSaveButton,
        QPushButton#profileChangePasswordButton {
            color: #071411;
            background-color: #54CDB7;
            border: none;
            border-radius: 8px;
            padding: 6px 16px;
            font-weight: 600;
        }

        QPushButton#loginButton:hover,
        QPushButton#registerButton:hover,
        QPushButton#profileSaveButton:hover,
        QPushButton#profileChangePasswordButton:hover {
            background-color: #69D8C4;
        }

        QPushButton#loginButton:disabled,
        QPushButton#registerButton:disabled,
        QPushButton#profileSaveButton:disabled,
        QPushButton#profileChangePasswordButton:disabled {
            color: #718078;
            background-color: #293B3A;
        }

        QPushButton#sendCodeButton,
        QPushButton#profileCloseButton {
            color: #DCE5EE;
            background-color: #1A2632;
            border: 1px solid #344454;
            border-radius: 8px;
            padding: 4px 10px;
        }

        QPushButton#sendCodeButton:hover,
        QPushButton#profileCloseButton:hover {
            background-color: #223142;
        }

        QPushButton#sendCodeButton:disabled,
        QPushButton#profileCloseButton:disabled {
            color: #718078;
            background-color: #17212C;
        }

        QLabel#authStatusLabel {
            color: #9FB0C0;
            background-color: transparent;
            font-size: 12px;
        }

        QDialog#profileDialog {
            background-color: #0B1016;
        }

        QLabel#profileTitleLabel {
            color: #E6EDF3;
            background-color: transparent;
            font-size: 16px;
            font-weight: 600;
        }

        QLabel#profileInfoLabel {
            color: #9FB0C0;
            background-color: transparent;
            font-size: 12px;
        }

        QLabel#profileSectionLabel {
            color: #69D8C4;
            background-color: transparent;
            font-size: 13px;
            font-weight: 600;
        }

        QLabel#profileStatusLabel {
            color: #9FB0C0;
            background-color: transparent;
            font-size: 12px;
        }

        QWidget#historyPanel {
            background-color: #111923;
            border: 1px solid #273442;
            border-radius: 14px;
        }

        QLabel#historyTitleLabel {
            color: #E6EDF3;
            background-color: transparent;
            font-size: 14px;
            font-weight: 600;
        }

        QPushButton#newConversationButton {
            color: #071411;
            background-color: #54CDB7;
            border: none;
            border-radius: 8px;
            padding: 6px 12px;
            font-weight: 600;
        }

        QPushButton#newConversationButton:hover {
            background-color: #69D8C4;
        }

        QPushButton#newConversationButton:disabled {
            color: #718078;
            background-color: #293B3A;
        }

        QPushButton#refreshHistoryButton,
        QPushButton#saveConversationButton {
            color: #DCE5EE;
            background-color: #1A2632;
            border: 1px solid #344454;
            border-radius: 8px;
            padding: 4px 10px;
        }

        QPushButton#refreshHistoryButton:hover,
        QPushButton#saveConversationButton:hover {
            background-color: #223142;
        }

        QPushButton#refreshHistoryButton:disabled,
        QPushButton#saveConversationButton:disabled {
            color: #718078;
            background-color: #17212C;
        }

        QLabel#currentConversationLabel {
            color: #69D8C4;
            background-color: transparent;
            font-size: 12px;
        }

        QListWidget#conversationList {
            color: #DCE5EE;
            background-color: transparent;
            border: none;
            outline: none;
            font-size: 13px;
        }

        QListWidget#conversationList::item {
            background-color: transparent;
            border: 1px solid transparent;
            border-radius: 8px;
            padding: 8px 10px;
            margin: 2px 0;
        }

        QListWidget#conversationList::item:hover {
            background-color: #17212C;
        }

        QListWidget#conversationList::item:selected {
            color: #071411;
            background-color: #54CDB7;
        }

        QListWidget#conversationList:disabled {
            color: #5D6B78;
        }

        QWidget#homeCanvas {
            background: qlineargradient(
                x1: 0, y1: 0, x2: 1, y2: 1,
                stop: 0 #141E29,
                stop: 1 #101720
            );
            border: 1px solid #273442;
            border-radius: 14px;
        }

        QTextEdit#chatView {
            color: #DCE5EE;
            background-color: #111923;
            border: 1px solid #273442;
            border-radius: 14px;
            padding: 18px 22px;
            font-size: 14px;
            selection-background-color: #276B60;
        }

        QWidget#composerPanel {
            background-color: #111923;
            border: 1px solid #344454;
            border-radius: 14px;
        }

        QPlainTextEdit#messageInput {
            color: #DCE5EE;
            background-color: transparent;
            border: none;
            font-size: 14px;
            selection-background-color: #276B60;
            padding: 4px;
        }

        QPushButton#sendButton {
            color: #071411;
            background-color: #54CDB7;
            border: none;
            border-radius: 8px;
            padding: 9px 22px;
            font-weight: 600;
        }

        QPushButton#sendButton:hover {
            background-color: #69D8C4;
        }

        QPushButton#sendButton:pressed {
            background-color: #3EAD9A;
        }

        QPushButton#sendButton:disabled {
            color: #718078;
            background-color: #293B3A;
        }

        QPushButton#attachButton {
            color: #DCE5EE;
            background-color: #1A2632;
            border: 1px solid #344454;
            border-radius: 8px;
            font-size: 18px;
            font-weight: 600;
        }

        QPushButton#attachButton:hover {
            background-color: #223142;
        }

        QWidget#attachmentBar {
            background-color: transparent;
        }

        QWidget#attachmentThumb {
            background-color: #0B1016;
            border: 1px solid #344454;
            border-radius: 8px;
        }

        QPushButton#attachmentRemove {
            color: #9FB0C0;
            background-color: transparent;
            border: none;
            font-size: 12px;
        }

        QPushButton#attachmentRemove:hover {
            color: #FF6B7A;
        }
    )");
}
