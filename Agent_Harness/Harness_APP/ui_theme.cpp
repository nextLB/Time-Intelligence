
#include "ui_theme.h"

#include <QApplication>
#include <QColor>
#include <QFont>
#include <QPalette>
#include <QSettings>
#include <QStyle>
#include <QStyleFactory>


// ============================================================
// 主题颜色定义
// ============================================================

static ThemeColors makeNightColors()
{
    ThemeColors c;

    c.windowBg      = "#0B1016";
    c.sidebarBg     = "#111923";
    c.surfaceBg     = "#111923";
    c.surfaceAlt    = "#17212C";
    c.inputBg       = "#0B1016";
    c.border        = "#344454";
    c.borderSoft    = "#273442";
    c.text          = "#E6EDF3";
    c.textSoft      = "#DCE5EE";
    c.textMuted     = "#9FB0C0";
    c.textOnAccent  = "#071411";
    c.accent        = "#54CDB7";
    c.accentHover   = "#69D8C4";
    c.accentPressed = "#3EAD9A";
    c.error         = "#FF6B7A";
    c.warning       = "#F2C97D";
    c.codeBg        = "#0B1016";
    c.codeText      = "#C9D1D9";
    c.selectionBg   = "#276B60";
    c.chatBgTop     = "#141E29";
    c.chatBgBottom  = "#101720";

    c.userBubbleBg      = "#123B35";
    c.assistantBubbleBg = "#131E29";
    c.toolCardBg        = "#0F1A24";
    c.bubbleBorder      = "#2C4350";
    c.tableHeaderBg     = "#1A2937";
    c.tableBorder       = "#33475A";

    return c;
}


static ThemeColors makeDayColors()
{
    ThemeColors c;

    // 白昼主题：中性灰白 + DeepSeek 蓝主色
    c.windowBg      = "#F3F5F7";
    c.sidebarBg     = "#FFFFFF";
    c.surfaceBg     = "#FFFFFF";
    c.surfaceAlt    = "#F8FAFC";
    c.inputBg       = "#F8FAFC";
    c.border        = "#DDE3EA";
    c.borderSoft    = "#E8EDF2";
    c.text          = "#1F2937";
    c.textSoft      = "#334155";
    c.textMuted     = "#64748B";
    c.textOnAccent  = "#FFFFFF";
    c.accent        = "#4D6BFE";
    c.accentHover   = "#6B85FF";
    c.accentPressed = "#3A57E8";
    c.error         = "#DC2626";
    c.warning       = "#B45309";
    c.codeBg        = "#F1F5F9";
    c.codeText      = "#334155";
    c.selectionBg   = "#DCE4FF";
    c.chatBgTop     = "#FFFFFF";
    c.chatBgBottom  = "#F8FAFC";

    c.userBubbleBg      = "#E8EEFF";
    c.assistantBubbleBg = "#F8FAFC";
    c.toolCardBg        = "#F1F5F9";
    c.bubbleBorder      = "#D8E1EC";
    c.tableHeaderBg     = "#EDF2F7";
    c.tableBorder       = "#CBD6E2";

    return c;
}


static AppTheme g_currentTheme = AppTheme::Night;


AppTheme currentTheme()
{
    return g_currentTheme;
}


const ThemeColors &themeColors(AppTheme theme)
{
    static const ThemeColors night = makeNightColors();
    static const ThemeColors day = makeDayColors();

    return theme == AppTheme::Day ? day : night;
}


// ============================================================
// QPalette
// ============================================================

static QPalette buildPalette(const ThemeColors &c)
{
    QPalette palette;

    palette.setColor(QPalette::Window, QColor(c.windowBg));
    palette.setColor(QPalette::WindowText, QColor(c.text));
    palette.setColor(QPalette::Base, QColor(c.surfaceBg));
    palette.setColor(QPalette::AlternateBase, QColor(c.surfaceAlt));
    palette.setColor(QPalette::ToolTipBase, QColor(c.surfaceAlt));
    palette.setColor(QPalette::ToolTipText, QColor(c.text));
    palette.setColor(QPalette::Text, QColor(c.textSoft));
    palette.setColor(QPalette::Button, QColor(c.surfaceAlt));
    palette.setColor(QPalette::ButtonText, QColor(c.text));
    palette.setColor(QPalette::BrightText, QColor(c.error));
    palette.setColor(QPalette::Highlight, QColor(c.accent));
    palette.setColor(QPalette::HighlightedText, QColor(c.textOnAccent));
    palette.setColor(QPalette::Link, QColor(c.accent));
    palette.setColor(QPalette::PlaceholderText, QColor(c.textMuted));

    return palette;
}


// ============================================================
// 全局 QSS
//
// 使用 {{token}} 占位，运行时替换成当前主题颜色。
// 新增控件时优先在这里补样式，避免颜色写进业务代码。
// ============================================================

static QString buildStyleSheet(const ThemeColors &c)
{
    QString qss = QStringLiteral(R"(
        QToolTip {
            color: {{text}};
            background-color: {{surfaceAlt}};
            border: 1px solid {{border}};
            padding: 5px 8px;
            border-radius: 6px;
        }

        QMainWindow#mainWindow,
        QWidget#rootSurface {
            background-color: {{windowBg}};
        }

        QLabel#authBrandLabel {
            color: {{text}};
            background-color: transparent;
            font-size: 26px;
            font-weight: 700;
        }

        QLabel#brandTitle {
            color: {{text}};
            background-color: transparent;
            font-size: 15px;
            font-weight: 700;
        }

        /* ---------- 手机顶栏 ---------- */

        QWidget#chatTopBar {
            background-color: transparent;
        }

        QLabel#phoneTitleLabel {
            color: {{text}};
            background-color: transparent;
            font-size: 13px;
            font-weight: 600;
        }

        QPushButton#phoneHistoryButton,
        QToolButton#phoneMenuButton {
            color: {{textSoft}};
            background-color: {{surfaceAlt}};
            border: 1px solid {{border}};
            border-radius: 6px;
            padding: 2px 10px;
            font-size: 12px;
        }

        QPushButton#phoneHistoryButton:hover,
        QToolButton#phoneMenuButton:hover {
            background-color: {{borderSoft}};
        }

        QPushButton#phoneHistoryButton:pressed,
        QToolButton#phoneMenuButton:pressed {
            background-color: {{surfaceAlt}};
        }

        /* ---------- 左上角菜单按钮 ---------- */

        QToolButton#sidebarMenuButton {
            color: {{textSoft}};
            background-color: transparent;
            border: 1px solid {{border}};
            border-radius: 6px;
            padding: 2px 8px;
            font-size: 13px;
        }

        QToolButton#sidebarMenuButton:hover {
            background-color: {{surfaceAlt}};
        }

        QToolButton#sidebarMenuButton:pressed {
            background-color: {{borderSoft}};
        }

        QToolButton#sidebarMenuButton::menu-indicator {
            image: none;
        }

        /* ---------- 弹出菜单 ---------- */

        QMenu {
            color: {{text}};
            background-color: {{surfaceBg}};
            border: 1px solid {{border}};
            border-radius: 8px;
            padding: 6px;
        }

        QMenu::item {
            padding: 7px 24px 7px 14px;
            border-radius: 6px;
        }

        QMenu::item:selected {
            color: {{textOnAccent}};
            background-color: {{accent}};
        }

        QMenu::separator {
            height: 1px;
            background-color: {{border}};
            margin: 6px 8px;
        }

        /* ---------- 连接设置弹窗 ---------- */

        QDialog#connectionDialog {
            background-color: {{windowBg}};
        }

        QLabel#connectionTitleLabel {
            color: {{text}};
            background-color: transparent;
            font-size: 16px;
            font-weight: 600;
        }

        QLabel#connectionStatusLabel,
        QLabel#connectionHintLabel {
            color: {{textMuted}};
            background-color: transparent;
            font-size: 12px;
        }

        QLabel#connectionFieldLabel {
            color: {{textSoft}};
            background-color: transparent;
            font-size: 12px;
        }

        QLineEdit#skKeyInput,
        QLineEdit#dingtalkUserIdInput,
        QLineEdit#dingtalkDeptIdInput {
            color: {{textSoft}};
            background-color: {{inputBg}};
            border: 1px solid {{border}};
            border-radius: 8px;
            padding: 6px 10px;
            font-size: 13px;
            selection-background-color: {{selectionBg}};
        }

        QPushButton#connectButton,
        QPushButton#disconnectButton {
            color: {{textOnAccent}};
            background-color: {{accent}};
            border: none;
            border-radius: 8px;
            padding: 6px 18px;
            font-weight: 600;
        }

        QPushButton#disconnectButton {
            color: {{text}};
            background-color: {{surfaceAlt}};
            border: 1px solid {{border}};
        }

        QPushButton#connectButton:hover {
            background-color: {{accentHover}};
        }

        QPushButton#disconnectButton:hover {
            background-color: {{borderSoft}};
        }

        QPushButton#connectButton:disabled,
        QPushButton#disconnectButton:disabled {
            color: {{textMuted}};
            background-color: {{borderSoft}};
            border: 1px solid {{border}};
        }

        QPushButton#connectionCloseButton {
            color: {{textSoft}};
            background-color: {{surfaceAlt}};
            border: 1px solid {{border}};
            border-radius: 8px;
            padding: 4px 14px;
        }

        QPushButton#connectionCloseButton:hover {
            background-color: {{borderSoft}};
        }

        /* ---------- 通用次级按钮 ---------- */

        QPushButton#profileButton,
        QPushButton#logoutButton,
        QPushButton#loadKeyButton {
            color: {{textSoft}};
            background-color: {{surfaceAlt}};
            border: 1px solid {{border}};
            border-radius: 8px;
            padding: 6px 12px;
        }

        QPushButton#profileButton:hover,
        QPushButton#logoutButton:hover,
        QPushButton#loadKeyButton:hover {
            background-color: {{borderSoft}};
        }

        QPushButton#profileButton:disabled,
        QPushButton#logoutButton:disabled,
        QPushButton#loadKeyButton:disabled {
            color: {{textMuted}};
            background-color: {{surfaceAlt}};
            border: 1px solid {{borderSoft}};
        }

        /* ---------- 页面容器 ---------- */

        QStackedWidget#pages,
        QWidget#authPage,
        QWidget#chatPage {
            background-color: transparent;
        }

        QWidget#authCard {
            background-color: {{surfaceBg}};
            border: 1px solid {{border}};
            border-radius: 16px;
        }

        QLabel#authTitleLabel {
            color: {{text}};
            background-color: transparent;
            font-size: 18px;
            font-weight: 600;
        }

        QTabWidget#authTabs::pane {
            border: none;
            background-color: transparent;
        }

        QTabBar::tab {
            color: {{textMuted}};
            background-color: transparent;
            border: none;
            padding: 8px 20px;
            font-size: 13px;
        }

        QTabBar::tab:selected {
            color: {{accent}};
            border-bottom: 2px solid {{accent}};
        }

        QLineEdit#loginAccountInput,
        QLineEdit#loginPasswordInput,
        QLineEdit#registerEmailInput,
        QLineEdit#registerCodeInput,
        QLineEdit#registerUsernameInput,
        QLineEdit#registerPasswordInput,
        QLineEdit#profileUsernameInput,
        QLineEdit#profileOldPasswordInput,
        QLineEdit#profileNewPasswordInput,
        QLineEdit#resetEmailInput,
        QLineEdit#resetCodeInput,
        QLineEdit#resetNewPasswordInput,
        QLineEdit#resetConfirmPasswordInput {
            color: {{textSoft}};
            background-color: {{inputBg}};
            border: 1px solid {{border}};
            border-radius: 8px;
            padding: 6px 10px;
            font-size: 13px;
            selection-background-color: {{selectionBg}};
        }

        QPushButton#loginButton,
        QPushButton#registerButton,
        QPushButton#profileSaveButton,
        QPushButton#profileChangePasswordButton,
        QPushButton#resetSubmitButton {
            color: {{textOnAccent}};
            background-color: {{accent}};
            border: none;
            border-radius: 8px;
            padding: 6px 16px;
            font-weight: 600;
        }

        QPushButton#loginButton:hover,
        QPushButton#registerButton:hover,
        QPushButton#profileSaveButton:hover,
        QPushButton#profileChangePasswordButton:hover,
        QPushButton#resetSubmitButton:hover {
            background-color: {{accentHover}};
        }

        QPushButton#loginButton:disabled,
        QPushButton#registerButton:disabled,
        QPushButton#profileSaveButton:disabled,
        QPushButton#profileChangePasswordButton:disabled,
        QPushButton#resetSubmitButton:disabled {
            color: {{textMuted}};
            background-color: {{borderSoft}};
        }

        QPushButton#sendCodeButton,
        QPushButton#profileCloseButton,
        QPushButton#resetSendCodeButton,
        QPushButton#resetCancelButton {
            color: {{textSoft}};
            background-color: {{surfaceAlt}};
            border: 1px solid {{border}};
            border-radius: 8px;
            padding: 4px 10px;
        }

        QPushButton#sendCodeButton:hover,
        QPushButton#profileCloseButton:hover,
        QPushButton#resetSendCodeButton:hover,
        QPushButton#resetCancelButton:hover {
            background-color: {{borderSoft}};
        }

        QPushButton#sendCodeButton:disabled,
        QPushButton#profileCloseButton:disabled,
        QPushButton#resetSendCodeButton:disabled,
        QPushButton#resetCancelButton:disabled {
            color: {{textMuted}};
            background-color: {{surfaceAlt}};
        }

        QPushButton#forgotPasswordButton {
            color: {{accent}};
            background-color: transparent;
            border: none;
            padding: 2px 0;
            font-size: 12px;
        }

        QPushButton#forgotPasswordButton:hover {
            color: {{accentHover}};
        }

        QPushButton#forgotPasswordButton:disabled {
            color: {{textMuted}};
        }

        /* ---------- 已保存账号 ---------- */

        QComboBox#savedAccountCombo {
            color: {{textSoft}};
            background-color: {{inputBg}};
            border: 1px solid {{border}};
            border-radius: 8px;
            padding: 4px 10px;
            font-size: 13px;
        }

        QComboBox#savedAccountCombo:hover,
        QComboBox#savedAccountCombo:focus {
            border-color: {{accent}};
        }

        QComboBox#savedAccountCombo:disabled {
            color: {{textMuted}};
            background-color: {{surfaceAlt}};
        }

        QComboBox#savedAccountCombo::drop-down {
            border: none;
            width: 22px;
        }

        QComboBox#savedAccountCombo QAbstractItemView {
            color: {{textSoft}};
            background-color: {{surfaceBg}};
            border: 1px solid {{border}};
            selection-background-color: {{selectionBg}};
            selection-color: {{text}};
            outline: none;
        }

        QPushButton#deleteSavedAccountButton {
            color: {{textSoft}};
            background-color: {{surfaceAlt}};
            border: 1px solid {{border}};
            border-radius: 8px;
            padding: 4px 10px;
        }

        QPushButton#deleteSavedAccountButton:hover {
            background-color: {{borderSoft}};
        }

        QPushButton#deleteSavedAccountButton:disabled {
            color: {{textMuted}};
            background-color: {{surfaceAlt}};
        }

        QCheckBox#rememberPasswordCheck {
            color: {{textMuted}};
            background-color: transparent;
            font-size: 12px;
            spacing: 6px;
        }

        QCheckBox#rememberPasswordCheck::indicator {
            width: 14px;
            height: 14px;
            border: 1px solid {{border}};
            border-radius: 4px;
            background-color: {{inputBg}};
        }

        QCheckBox#rememberPasswordCheck::indicator:hover {
            border-color: {{accent}};
        }

        QCheckBox#rememberPasswordCheck::indicator:checked {
            background-color: {{accent}};
            border-color: {{accent}};
        }

        QLabel#authStatusLabel {
            color: {{textMuted}};
            background-color: transparent;
            font-size: 12px;
        }

        QDialog#profileDialog,
        QDialog#resetPasswordDialog,
        QDialog#mailboxDialog {
            background-color: {{windowBg}};
        }

        QLabel#profileTitleLabel,
        QLabel#resetTitleLabel {
            color: {{text}};
            background-color: transparent;
            font-size: 16px;
            font-weight: 600;
        }

        QLabel#profileInfoLabel,
        QLabel#resetHintLabel {
            color: {{textMuted}};
            background-color: transparent;
            font-size: 12px;
        }

        QLabel#profileSectionLabel {
            color: {{accent}};
            background-color: transparent;
            font-size: 13px;
            font-weight: 600;
        }

        QLabel#profileStatusLabel,
        QLabel#resetStatusLabel {
            color: {{textMuted}};
            background-color: transparent;
            font-size: 12px;
        }

        /* ---------- 左侧栏 ---------- */

        QWidget#historyPanel {
            background-color: {{sidebarBg}};
            border: 1px solid {{borderSoft}};
            border-radius: 14px;
        }

        QLabel#historyTitleLabel {
            color: {{text}};
            background-color: transparent;
            font-size: 13px;
            font-weight: 600;
        }

        QPushButton#newConversationButton {
            color: {{textOnAccent}};
            background-color: {{accent}};
            border: none;
            border-radius: 8px;
            padding: 6px 12px;
            font-weight: 600;
        }

        QPushButton#newConversationButton:hover {
            background-color: {{accentHover}};
        }

        QPushButton#newConversationButton:disabled {
            color: {{textMuted}};
            background-color: {{borderSoft}};
        }

        QPushButton#refreshHistoryButton,
        QPushButton#saveConversationButton {
            color: {{textSoft}};
            background-color: {{surfaceAlt}};
            border: 1px solid {{border}};
            border-radius: 8px;
            padding: 2px 8px;
            font-size: 12px;
        }

        QPushButton#refreshHistoryButton:hover,
        QPushButton#saveConversationButton:hover {
            background-color: {{borderSoft}};
        }

        QPushButton#refreshHistoryButton:disabled,
        QPushButton#saveConversationButton:disabled {
            color: {{textMuted}};
            background-color: {{surfaceAlt}};
        }

        QLabel#currentConversationLabel {
            color: {{accent}};
            background-color: transparent;
            font-size: 12px;
        }

        QListWidget#conversationList {
            color: {{textSoft}};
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
            background-color: {{surfaceAlt}};
        }

        QListWidget#conversationList::item:selected {
            color: {{textOnAccent}};
            background-color: {{accent}};
        }

        QListWidget#conversationList:disabled {
            color: {{textMuted}};
        }

        /* ---------- 钉钉信箱 ---------- */

        QLabel#mailboxTitle {
            color: {{text}};
            background-color: transparent;
            font-size: 16px;
            font-weight: 600;
        }

        QLabel#mailboxStatusLabel {
            color: {{textMuted}};
            background-color: transparent;
            font-size: 12px;
        }

        QLabel#mailboxSectionLabel {
            color: {{textSoft}};
            background-color: transparent;
            font-size: 13px;
            font-weight: 600;
        }

        QPushButton#mailboxRefreshButton,
        QPushButton#mailboxMarkAllButton,
        QPushButton#mailboxDeleteButton,
        QPushButton#mailboxCloseButton {
            color: {{textSoft}};
            background-color: {{surfaceAlt}};
            border: 1px solid {{border}};
            border-radius: 8px;
            padding: 4px 12px;
        }

        QPushButton#mailboxRefreshButton:hover,
        QPushButton#mailboxMarkAllButton:hover,
        QPushButton#mailboxDeleteButton:hover,
        QPushButton#mailboxCloseButton:hover {
            background-color: {{borderSoft}};
        }

        QPushButton#mailboxRefreshButton:disabled,
        QPushButton#mailboxMarkAllButton:disabled,
        QPushButton#mailboxDeleteButton:disabled,
        QPushButton#mailboxCloseButton:disabled {
            color: {{textMuted}};
            background-color: {{surfaceAlt}};
        }

        QListWidget#mailboxList {
            color: {{textSoft}};
            background-color: {{surfaceBg}};
            border: 1px solid {{borderSoft}};
            border-radius: 10px;
            outline: none;
            padding: 4px;
            font-size: 13px;
        }

        QListWidget#mailboxList::item {
            background-color: transparent;
            border: none;
        }

        QTextBrowser#mailboxDetailView {
            color: {{textSoft}};
            background-color: {{surfaceBg}};
            border: 1px solid {{borderSoft}};
            border-radius: 10px;
            padding: 16px;
            selection-background-color: {{selectionBg}};
        }

        QSplitter#mailboxSplitter::handle {
            background-color: {{borderSoft}};
        }

        QFrame#sidebarSeparator {
            background-color: {{borderSoft}};
            border: none;
        }

        QWidget#accountRow {
            background-color: transparent;
        }

        QLabel#accountAvatar {
            color: {{textOnAccent}};
            background-color: {{accent}};
            border-radius: 16px;
            font-size: 14px;
            font-weight: 700;
        }

        QLabel#userIdLabel {
            color: {{textSoft}};
            background-color: transparent;
            font-size: 12px;
        }

        QWidget#accountRow QPushButton#profileButton {
            color: {{textSoft}};
            background-color: transparent;
            border: 1px solid {{border}};
            border-radius: 6px;
            padding: 0px;
            font-size: 14px;
        }

        QWidget#accountRow QPushButton#profileButton:hover {
            background-color: {{surfaceAlt}};
        }

        QWidget#accountRow QPushButton#logoutButton {
            color: {{textSoft}};
            background-color: transparent;
            border: 1px solid {{border}};
            border-radius: 6px;
            padding: 2px 8px;
            font-size: 12px;
        }

        QWidget#accountRow QPushButton#logoutButton:hover {
            background-color: {{surfaceAlt}};
        }

        /* ---------- 聊天卡片 ---------- */

        QWidget#homeCanvas {
            background: qlineargradient(
                x1: 0, y1: 0, x2: 1, y2: 1,
                stop: 0 {{chatBgTop}},
                stop: 1 {{chatBgBottom}}
            );
            border: 1px solid {{borderSoft}};
            border-radius: 14px;
        }

        QTextEdit#chatView {
            color: {{textSoft}};
            background-color: {{surfaceBg}};
            border: 1px solid {{borderSoft}};
            border-radius: 14px;
            padding: 18px 22px;
            font-size: 14px;
            selection-background-color: {{selectionBg}};
        }

        QWidget#composerPanel {
            background-color: {{surfaceBg}};
            border: 1px solid {{border}};
            border-radius: 14px;
        }

        QLabel#engineStatusLabel {
            color: {{accentHover}};
            background-color: transparent;
            font-size: 12px;
            padding: 0 4px;
        }

        QPlainTextEdit#messageInput {
            color: {{textSoft}};
            background-color: transparent;
            border: none;
            font-size: 14px;
            selection-background-color: {{selectionBg}};
            padding: 4px;
        }

        QPushButton#sendButton {
            color: {{textOnAccent}};
            background-color: {{accent}};
            border: none;
            border-radius: 8px;
            padding: 9px 22px;
            font-weight: 600;
        }

        QPushButton#sendButton:hover {
            background-color: {{accentHover}};
        }

        QPushButton#sendButton:pressed {
            background-color: {{accentPressed}};
        }

        QPushButton#sendButton:disabled {
            color: {{textMuted}};
            background-color: {{borderSoft}};
        }

        QPushButton#attachButton {
            color: {{textSoft}};
            background-color: {{surfaceAlt}};
            border: 1px solid {{border}};
            border-radius: 8px;
            font-size: 18px;
            font-weight: 600;
        }

        QPushButton#attachButton:hover {
            background-color: {{borderSoft}};
        }

        QWidget#attachmentBar {
            background-color: transparent;
        }

        QWidget#attachmentThumb {
            background-color: {{inputBg}};
            border: 1px solid {{border}};
            border-radius: 8px;
        }

        QPushButton#attachmentRemove {
            color: {{textMuted}};
            background-color: transparent;
            border: none;
            font-size: 12px;
        }

        QPushButton#attachmentRemove:hover {
            color: {{error}};
        }

        /* ---------- 文件附件 ---------- */

        QWidget#fileAttachmentBar {
            background-color: transparent;
        }

        QWidget#fileChip {
            background-color: {{surfaceAlt}};
            border: 1px solid {{border}};
            border-radius: 8px;
        }

        QLabel#fileChipIcon {
            color: {{textOnAccent}};
            background-color: {{accent}};
            border-radius: 6px;
            font-size: 10px;
            font-weight: 700;
        }

        QLabel#fileChipName {
            color: {{textSoft}};
            background-color: transparent;
            font-size: 12px;
        }

        QLabel#fileChipSize {
            color: {{textMuted}};
            background-color: transparent;
            font-size: 10px;
        }

        QPushButton#fileChipRemove {
            color: {{textMuted}};
            background-color: transparent;
            border: none;
            font-size: 14px;
        }

        QPushButton#fileChipRemove:hover {
            color: {{error}};
        }

        /* ---------- 文件上传进度 ---------- */

        QWidget#uploadProgressRow {
            background-color: transparent;
        }

        QLabel#uploadFileNameLabel {
            color: {{textSoft}};
            background-color: transparent;
            font-size: 12px;
        }

        QLabel#uploadStatusLabel {
            color: {{textMuted}};
            background-color: transparent;
            font-size: 11px;
        }

        QProgressBar#uploadProgressBar {
            background-color: {{surfaceAlt}};
            border: 1px solid {{border}};
            border-radius: 5px;
        }

        QProgressBar#uploadProgressBar::chunk {
            background-color: {{accent}};
            border-radius: 4px;
        }

        QPushButton#uploadCancelButton {
            color: {{textSoft}};
            background-color: {{surfaceAlt}};
            border: 1px solid {{border}};
            border-radius: 6px;
            padding: 2px 8px;
            font-size: 11px;
        }

        QPushButton#uploadCancelButton:hover {
            background-color: {{borderSoft}};
        }

        QPushButton#uploadCancelButton:disabled {
            color: {{textMuted}};
        }

        /* ---------- 滚动条 ---------- */

        QScrollBar:vertical {
            background: transparent;
            width: 10px;
            margin: 2px;
        }

        QScrollBar::handle:vertical {
            background: {{border}};
            min-height: 30px;
            border-radius: 5px;
        }

        QScrollBar::handle:vertical:hover {
            background: {{textMuted}};
        }

        QScrollBar::add-line:vertical,
        QScrollBar::sub-line:vertical {
            height: 0px;
            background: transparent;
        }

        QScrollBar::add-page:vertical,
        QScrollBar::sub-page:vertical {
            background: transparent;
        }

        QScrollBar:horizontal {
            background: transparent;
            height: 10px;
            margin: 2px;
        }

        QScrollBar::handle:horizontal {
            background: {{border}};
            min-width: 30px;
            border-radius: 5px;
        }

        QScrollBar::handle:horizontal:hover {
            background: {{textMuted}};
        }

        QScrollBar::add-line:horizontal,
        QScrollBar::sub-line:horizontal {
            width: 0px;
            background: transparent;
        }

        QScrollBar::add-page:horizontal,
        QScrollBar::sub-page:horizontal {
            background: transparent;
        }

        /* ---------- 对话框通用 ---------- */

        QMessageBox {
            background-color: {{surfaceBg}};
        }

        QMessageBox QLabel {
            color: {{text}};
        }
    )");

    qss.replace(QStringLiteral("{{windowBg}}"), c.windowBg);
    qss.replace(QStringLiteral("{{sidebarBg}}"), c.sidebarBg);
    qss.replace(QStringLiteral("{{surfaceBg}}"), c.surfaceBg);
    qss.replace(QStringLiteral("{{surfaceAlt}}"), c.surfaceAlt);
    qss.replace(QStringLiteral("{{inputBg}}"), c.inputBg);
    qss.replace(QStringLiteral("{{borderSoft}}"), c.borderSoft);
    qss.replace(QStringLiteral("{{border}}"), c.border);
    qss.replace(QStringLiteral("{{textOnAccent}}"), c.textOnAccent);
    qss.replace(QStringLiteral("{{textMuted}}"), c.textMuted);
    qss.replace(QStringLiteral("{{textSoft}}"), c.textSoft);
    qss.replace(QStringLiteral("{{text}}"), c.text);
    qss.replace(QStringLiteral("{{accentHover}}"), c.accentHover);
    qss.replace(QStringLiteral("{{accentPressed}}"), c.accentPressed);
    qss.replace(QStringLiteral("{{accent}}"), c.accent);
    qss.replace(QStringLiteral("{{error}}"), c.error);
    qss.replace(QStringLiteral("{{warning}}"), c.warning);
    qss.replace(QStringLiteral("{{codeBg}}"), c.codeBg);
    qss.replace(QStringLiteral("{{codeText}}"), c.codeText);
    qss.replace(QStringLiteral("{{selectionBg}}"), c.selectionBg);
    qss.replace(QStringLiteral("{{chatBgTop}}"), c.chatBgTop);
    qss.replace(QStringLiteral("{{chatBgBottom}}"), c.chatBgBottom);

    return qss;
}


// ============================================================
// 应用主题
// ============================================================

void applyTheme(QApplication &app, AppTheme theme)
{
    // Fusion 风格只初始化一次；切换主题时只换调色板和 QSS。
    static bool styleInitialized = false;

    if (!styleInitialized) {
        if (QStyle *fusion = QStyleFactory::create("Fusion")) {
            app.setStyle(fusion);
        }

        QFont appFont("Segoe UI");
        appFont.setPointSize(10);
        app.setFont(appFont);

        styleInitialized = true;
    }

    g_currentTheme = theme;

    const ThemeColors &c = themeColors(theme);

    app.setPalette(buildPalette(c));
    app.setStyleSheet(buildStyleSheet(c));
}


void applyDarkTheme(QApplication &app)
{
    applyTheme(app, AppTheme::Night);
}


// ============================================================
// 主题持久化
// ============================================================

AppTheme loadThemeSetting()
{
    QSettings settings;
    const QString value = settings
        .value(QStringLiteral("ui/theme"), QStringLiteral("night"))
        .toString()
        .trimmed()
        .toLower();

    return value == QStringLiteral("day")
        ? AppTheme::Day
        : AppTheme::Night;
}


void saveThemeSetting(AppTheme theme)
{
    QSettings settings;
    settings.setValue(
        QStringLiteral("ui/theme"),
        theme == AppTheme::Day
            ? QStringLiteral("day")
            : QStringLiteral("night")
    );
}
