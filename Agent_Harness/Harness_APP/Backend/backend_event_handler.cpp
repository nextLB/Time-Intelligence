#include "backend_event_handler.h"

#include "backend_approval_notification.h"
#include "backend_renderer.h"
#include "main_window.h"
#include "ui_theme.h"

#include <QCheckBox>
#include <QComboBox>
#include <QDialog>
#include <QJsonArray>
#include <QJsonDocument>
#include <QJsonObject>
#include <QJsonParseError>
#include <QLabel>
#include <QLineEdit>
#include <QListWidget>
#include <QListWidgetItem>
#include <QPlainTextEdit>
#include <QPushButton>
#include <QStackedWidget>
#include <QTextEdit>
#include <QTimer>

#include <cstdio>


// ============================================================
// backend_event_handler.cpp
//
// 上半部分：界面状态控制（页面、按钮、整体复位、个人信息弹窗）。
// 下半部分：handleBackendEvent 事件分发。
//
// 说明：
//   - 本文件中的颜色来自 ui_theme 的当前主题，仅影响客户端显示；
//   - displayMessages 仅用于主题切换时本地重绘；
//   - 事件类型、字段、时序与 Agent 通信完全不变。
// ============================================================


// ============================================================
//  一、界面状态控制
// ============================================================

void setAccountLabel(
    const BackendUiRefs &ui,
    const BackendState &state
)
{
    // 同一份账号状态同时更新两处：
    //   userIdLabel      —— 桌面/紧凑模式连接面板里的状态
    //   phoneStatusLabel —— 手机顶栏中间的状态文字
    QString text;
    QString phoneText;

    if (!state.loggedIn) {
        text = "未登录";
        phoneText = text;
    } else {
        const QString name = state.accountUsername.isEmpty()
            ? state.accountEmail
            : state.accountUsername;

        if (state.connected && !state.model.isEmpty()) {
            text = QString("%1 · %2").arg(name).arg(state.model);
            phoneText = text;
        } else {
            text = QString("已登录：%1（未连接）").arg(name);
            // 手机顶栏空间有限，省略“已登录”前缀。
            phoneText = QString("%1（未连接）").arg(name);
        }
    }

    if (ui.userIdLabel) {
        ui.userIdLabel->setText(text);
    }

    if (ui.phoneStatusLabel) {
        ui.phoneStatusLabel->setText(phoneText);
        ui.phoneStatusLabel->setToolTip(text);
    }

    // UI-only：同步连接设置弹窗里的状态文字和侧栏头像，
    // 不改变任何账号/连接业务逻辑。
    if (ui.connectionStatusLabel) {
        ui.connectionStatusLabel->setText(text);
    }

    if (ui.accountAvatarLabel) {
        QString avatar = "?";

        if (state.loggedIn) {
            const QString name = state.accountUsername.isEmpty()
                ? state.accountEmail
                : state.accountUsername;

            if (!name.isEmpty()) {
                avatar = name.left(1).toUpper();
            }
        }

        ui.accountAvatarLabel->setText(avatar);
    }
}


void showAuthPage(const BackendUiRefs &ui)
{
    if (ui.pages && ui.authPage) {
        ui.pages->setCurrentWidget(ui.authPage);
    }
}


void showChatPage(const BackendUiRefs &ui)
{
    if (ui.pages && ui.chatPage) {
        ui.pages->setCurrentWidget(ui.chatPage);
    }
}


void setAuthStatus(
    const BackendUiRefs &ui,
    const QString &text
)
{
    if (ui.authStatusLabel) {
        ui.authStatusLabel->setText(text);
    }
}


void setAuthControlsEnabled(
    const BackendUiRefs &ui,
    const BackendState &state
)
{
    const bool enabled = !state.loggedIn && !state.authBusy;

    if (ui.loginAccountInput) {
        ui.loginAccountInput->setEnabled(enabled);
    }

    if (ui.loginPasswordInput) {
        ui.loginPasswordInput->setEnabled(enabled);
    }

    if (ui.loginButton) {
        ui.loginButton->setEnabled(enabled);
    }

    if (ui.registerEmailInput) {
        ui.registerEmailInput->setEnabled(enabled);
    }

    if (ui.registerCodeInput) {
        ui.registerCodeInput->setEnabled(enabled);
    }

    if (ui.sendCodeButton) {
        ui.sendCodeButton->setEnabled(enabled);
    }

    if (ui.registerUsernameInput) {
        ui.registerUsernameInput->setEnabled(enabled);
    }

    if (ui.registerPasswordInput) {
        ui.registerPasswordInput->setEnabled(enabled);
    }

    if (ui.registerButton) {
        ui.registerButton->setEnabled(enabled);
    }

    // 已保存账号控件与登录/注册输入框同步启停。
    if (ui.savedAccountCombo) {
        ui.savedAccountCombo->setEnabled(enabled);
    }

    if (ui.deleteSavedAccountButton) {
        const int accountId = ui.savedAccountCombo
            ? ui.savedAccountCombo->currentData().toInt()
            : 0;

        ui.deleteSavedAccountButton->setEnabled(
            enabled && accountId > 0
        );
    }

    if (ui.rememberPasswordCheck) {
        ui.rememberPasswordCheck->setEnabled(enabled);
    }

    if (ui.forgotPasswordButton) {
        ui.forgotPasswordButton->setEnabled(enabled);
    }
}


void setResetControlsEnabled(
    const BackendUiRefs &ui,
    const BackendState &state
)
{
    const bool enabled = !state.resetBusy;

    if (ui.resetEmailInput) {
        ui.resetEmailInput->setEnabled(enabled);
    }

    if (ui.resetCodeInput) {
        ui.resetCodeInput->setEnabled(enabled);
    }

    if (ui.resetSendCodeButton) {
        ui.resetSendCodeButton->setEnabled(enabled);
    }

    if (ui.resetNewPasswordInput) {
        ui.resetNewPasswordInput->setEnabled(enabled);
    }

    if (ui.resetConfirmPasswordInput) {
        ui.resetConfirmPasswordInput->setEnabled(enabled);
    }

    if (ui.resetSubmitButton) {
        ui.resetSubmitButton->setEnabled(enabled);
    }

    if (ui.resetCancelButton) {
        ui.resetCancelButton->setEnabled(enabled);
    }
}


void setHistoryControlsEnabled(
    const BackendUiRefs &ui,
    const BackendState &state
)
{
    // 历史浏览只依赖账号登录，不再依赖 sk-key / 模型会话。
    const bool accountReady =
        state.loggedIn &&
        !state.assistantActive &&
        !state.historyBusy &&
        !state.uploadBusy;

    // 新建（服务端）和手动保存仍需要模型会话。
    const bool sessionReady = accountReady && state.connected;

    if (ui.newConversationButton) {
        ui.newConversationButton->setEnabled(accountReady);
    }

    if (ui.refreshHistoryButton) {
        ui.refreshHistoryButton->setEnabled(accountReady);
    }

    if (ui.saveConversationButton) {
        ui.saveConversationButton->setEnabled(sessionReady);
    }

    if (ui.conversationList) {
        ui.conversationList->setEnabled(accountReady);
    }
}


void setAccountControlsEnabled(
    const BackendUiRefs &ui,
    const BackendState &state
)
{
    const bool enabled =
        state.loggedIn &&
        !state.assistantActive &&
        !state.accountBusy &&
        !state.uploadBusy;

    if (ui.profileButton) {
        ui.profileButton->setEnabled(enabled);
    }

    if (ui.logoutButton) {
        ui.logoutButton->setEnabled(enabled);
    }

    const bool actionsEnabled =
        state.loggedIn && !state.accountBusy;

    if (ui.profileSaveButton) {
        ui.profileSaveButton->setEnabled(actionsEnabled);
    }

    if (ui.profileChangePasswordButton) {
        ui.profileChangePasswordButton->setEnabled(actionsEnabled);
    }
}


void setBackendUiDisconnected(
    const BackendUiRefs &ui,
    BackendState &state,
    bool keepHistory
)
{
    // 先停掉流式渲染和工具渲染，避免断线后定时器继续操作控件。
    resetAssistantRenderState(state);
    resetToolRenderState(state);

    if (ui.engineStatusLabel) {
        ui.engineStatusLabel->clear();
        ui.engineStatusLabel->hide();
    }

    state.connected = false;
    state.userId = 0;
    state.skKey.clear();
    state.model.clear();
    state.historyBusy = false;
    state.uploadBusy = false;

    if (!keepHistory) {
        state.currentConversationId.clear();
        state.currentConversationTitle.clear();
    }

    if (ui.connectButton) {
        ui.connectButton->setEnabled(state.loggedIn);
    }

    if (ui.disconnectButton) {
        ui.disconnectButton->setEnabled(false);
    }

    if (ui.sendButton) {
        ui.sendButton->setEnabled(false);
    }

    // 未连接模型时禁止输入和传图，历史浏览不受影响。
    if (ui.messageInput) {
        ui.messageInput->setEnabled(false);
        ui.messageInput->setPlaceholderText(
            "输入 sk-key 连接后可对话"
        );
    }

    if (ui.attachButton) {
        ui.attachButton->setEnabled(false);
    }

    setAccountLabel(ui, state);

    if (!keepHistory && ui.conversationList) {
        ui.conversationList->clear();
    }

    setCurrentConversationLabel(ui, state);
    setHistoryControlsEnabled(ui, state);
    setAccountControlsEnabled(ui, state);
}


void setBackendUiUnauthenticated(
    const BackendUiRefs &ui,
    BackendState &state
)
{
    setBackendUiDisconnected(ui, state);

    state.loggedIn = false;
    state.accountId = 0;
    state.accountEmail.clear();
    state.accountUsername.clear();
    state.authBusy = false;
    state.resetBusy = false;
    state.accountBusy = false;

    // UI-only：退出登录/断线时清空展示记录并收起连接弹窗。
    // displayMessages 只用于主题重绘，不参与协议与历史存储。
    state.displayMessages = QJsonArray();

    if (ui.connectionDialog) {
        ui.connectionDialog->hide();
    }

    if (ui.connectButton) {
        ui.connectButton->setEnabled(false);
    }

    if (ui.loginPasswordInput) {
        ui.loginPasswordInput->clear();
    }

    if (ui.registerPasswordInput) {
        ui.registerPasswordInput->clear();
    }

    if (ui.registerCodeInput) {
        ui.registerCodeInput->clear();
    }

    if (ui.dingtalkUserIdInput) {
        ui.dingtalkUserIdInput->clear();
    }

    if (ui.dingtalkDeptIdInput) {
        ui.dingtalkDeptIdInput->clear();
    }

    if (ui.profileDialog) {
        ui.profileDialog->hide();
    }

    if (ui.profileOldPasswordInput) {
        ui.profileOldPasswordInput->clear();
    }

    if (ui.profileNewPasswordInput) {
        ui.profileNewPasswordInput->clear();
    }

    if (ui.profileStatusLabel) {
        ui.profileStatusLabel->clear();
    }

    if (ui.resetPasswordDialog) {
        ui.resetPasswordDialog->hide();
    }

    if (ui.resetEmailInput) {
        ui.resetEmailInput->clear();
    }

    if (ui.resetCodeInput) {
        ui.resetCodeInput->clear();
    }

    if (ui.resetNewPasswordInput) {
        ui.resetNewPasswordInput->clear();
    }

    if (ui.resetConfirmPasswordInput) {
        ui.resetConfirmPasswordInput->clear();
    }

    if (ui.resetStatusLabel) {
        ui.resetStatusLabel->clear();
    }

    setAccountLabel(ui, state);
    showAuthPage(ui);
    setAuthControlsEnabled(ui, state);
    setResetControlsEnabled(ui, state);
    setAccountControlsEnabled(ui, state);
    setHistoryControlsEnabled(ui, state);
}


void openProfileDialog(
    const BackendUiRefs &ui,
    const BackendState &state
)
{
    if (!ui.profileDialog) {
        return;
    }

    if (ui.profileAccountIdLabel) {
        ui.profileAccountIdLabel->setText(
            QString("账号 ID：%1").arg(state.accountId)
        );
    }

    if (ui.profileEmailLabel) {
        ui.profileEmailLabel->setText(
            "邮箱：" + state.accountEmail
        );
    }

    if (ui.profileUsernameInput) {
        ui.profileUsernameInput->setText(
            state.accountUsername
        );
    }

    if (ui.profileOldPasswordInput) {
        ui.profileOldPasswordInput->clear();
    }

    if (ui.profileNewPasswordInput) {
        ui.profileNewPasswordInput->clear();
    }

    if (ui.profileStatusLabel) {
        ui.profileStatusLabel->clear();
    }

    setAccountControlsEnabled(ui, state);

    ui.profileDialog->show();
    ui.profileDialog->raise();
    ui.profileDialog->activateWindow();
}


// ============================================================
//  二、后端事件总入口
//
// 一条后端事件 -> 更新 BackendState -> 调用 renderer 中的渲染函数。
// ============================================================

void handleBackendEvent(
    const QByteArray &line,
    const BackendUiRefs &ui,
    BackendState &state
)
{
    QJsonParseError parseError;

    const QJsonDocument document =
        QJsonDocument::fromJson(line, &parseError);

    if (parseError.error != QJsonParseError::NoError ||
        !document.isObject()) {

        fprintf(
            stderr,
            "[Harness] Invalid backend JSON event: %s\n",
            parseError.errorString().toUtf8().constData()
        );

        fflush(stderr);

        return;
    }

    const QJsonObject event = document.object();

    const QString eventType =
        event.value("type").toString();

    // --------------------------------------------------------
    // 0. 账号相关
    // --------------------------------------------------------

    if (eventType == "registered" ||
        eventType == "logged_in") {

        state.loggedIn = true;
        state.accountId = event.value("account_id").toInt(0);
        state.accountEmail = event.value("email").toString();
        state.accountUsername =
            event.value("username").toString();
        state.authBusy = false;
        state.accountBusy = false;

        if (ui.profileDialog) {
            ui.profileDialog->hide();
        }

        if (ui.loginPasswordInput) {
            ui.loginPasswordInput->clear();
        }

        if (ui.registerPasswordInput) {
            ui.registerPasswordInput->clear();
        }

        if (ui.registerCodeInput) {
            ui.registerCodeInput->clear();
        }

        if (ui.chatView) {
            ui.chatView->clear();
        }

        // UI-only：新账号登录后清空主题重绘用的展示记录。
        state.displayMessages = QJsonArray();

        setBackendUiDisconnected(ui, state);

        // 用账号保存的钉钉默认身份预填连接设置。
        if (ui.dingtalkUserIdInput) {
            ui.dingtalkUserIdInput->setText(
                event.value("dingtalk_user_id").toString()
            );
        }

        if (ui.dingtalkDeptIdInput) {
            const int deptId =
                event.value("dingtalk_dept_id").toInt(0);

            ui.dingtalkDeptIdInput->setText(
                deptId > 0
                    ? QString::number(deptId)
                    : QString()
            );
        }

        showChatPage(ui);
        setAuthStatus(ui, QString());
        setAuthControlsEnabled(ui, state);
        setAccountControlsEnabled(ui, state);

        const QString name = state.accountUsername.isEmpty()
            ? state.accountEmail
            : state.accountUsername;

        appendChatNotice(
            ui,
            state,
            QString(
                "登录成功：%1，正在加载历史对话；"
                "输入 sk-key 连接后可继续聊天"
            ).arg(name),
            themeColors(currentTheme()).accentHover
        );

        if (ui.skKeyInput) {
            ui.skKeyInput->setFocus();
        }
    }

    else if (eventType == "code_sent") {
        state.authBusy = false;
        setAuthControlsEnabled(ui, state);

        const int expiresIn =
            event.value("expires_in").toInt(300);
        const int minutes = (expiresIn + 59) / 60;

        setAuthStatus(
            ui,
            QString("验证码已发送，%1 分钟内有效")
                .arg(minutes)
        );

        if (ui.registerCodeInput) {
            ui.registerCodeInput->setFocus();
        }
    }

    else if (eventType == "auth_error") {
        state.authBusy = false;
        setAuthControlsEnabled(ui, state);

        setAuthStatus(
            ui,
            "错误：" + event.value("message").toString()
        );
    }

    // --------------------------------------------------------
    // 0.2 忘记密码 / 重置密码
    // --------------------------------------------------------

    else if (eventType == "reset_code_sent") {
        state.resetBusy = false;
        setResetControlsEnabled(ui, state);

        const int expiresIn =
            event.value("expires_in").toInt(300);
        const int minutes = (expiresIn + 59) / 60;

        if (ui.resetStatusLabel) {
            ui.resetStatusLabel->setText(
                QString("验证码已发送，%1 分钟内有效")
                    .arg(minutes)
            );
        }

        if (ui.resetCodeInput) {
            ui.resetCodeInput->setFocus();
        }
    }

    else if (eventType == "reset_error") {
        state.resetBusy = false;
        setResetControlsEnabled(ui, state);

        if (ui.resetStatusLabel) {
            ui.resetStatusLabel->setText(
                "错误：" + event.value("message").toString()
            );
        }
    }

    else if (eventType == "password_reset") {
        state.resetBusy = false;
        setResetControlsEnabled(ui, state);

        const QString email =
            event.value("email").toString();
        const QString message = event.value("message").toString(
            "密码已重置，请使用新密码登录"
        );

        if (ui.resetPasswordDialog) {
            ui.resetPasswordDialog->hide();
        }

        if (ui.resetEmailInput) {
            ui.resetEmailInput->clear();
        }

        if (ui.resetCodeInput) {
            ui.resetCodeInput->clear();
        }

        if (ui.resetNewPasswordInput) {
            ui.resetNewPasswordInput->clear();
        }

        if (ui.resetConfirmPasswordInput) {
            ui.resetConfirmPasswordInput->clear();
        }

        if (ui.resetStatusLabel) {
            ui.resetStatusLabel->clear();
        }

        if (ui.loginAccountInput && !email.isEmpty()) {
            ui.loginAccountInput->setText(email);
        }

        if (ui.loginPasswordInput) {
            ui.loginPasswordInput->clear();
        }

        setAuthStatus(ui, message);

        if (ui.loginPasswordInput) {
            ui.loginPasswordInput->setFocus();
        }
    }

    else if (eventType == "profile_updated") {
        state.accountBusy = false;
        state.accountUsername =
            event.value("username").toString();
        state.accountEmail = event.value("email").toString();

        if (ui.profileUsernameInput) {
            ui.profileUsernameInput->setText(
                state.accountUsername
            );
        }

        if (ui.loginAccountInput) {
            ui.loginAccountInput->setText(
                state.accountUsername
            );
        }

        if (ui.profileStatusLabel) {
            ui.profileStatusLabel->setText("用户名已更新");
        }

        setAccountLabel(ui, state);
        setAccountControlsEnabled(ui, state);
    }

    else if (eventType == "password_changed") {
        state.accountBusy = false;

        if (ui.profileOldPasswordInput) {
            ui.profileOldPasswordInput->clear();
        }

        if (ui.profileNewPasswordInput) {
            ui.profileNewPasswordInput->clear();
        }

        if (ui.profileStatusLabel) {
            ui.profileStatusLabel->setText("密码修改成功");
        }

        setAccountControlsEnabled(ui, state);
    }

    else if (eventType == "profile_error") {
        state.accountBusy = false;

        if (ui.profileStatusLabel) {
            ui.profileStatusLabel->setText(
                "错误：" + event.value("message").toString()
            );
        }

        setAccountControlsEnabled(ui, state);
    }

    else if (eventType == "logged_out") {
        state.accountBusy = false;

        if (ui.profileDialog) {
            ui.profileDialog->hide();
        }

        setBackendUiUnauthenticated(ui, state);
        setAuthStatus(ui, "已退出登录，可以切换账号");
    }

    // --------------------------------------------------------
    // 0.5 钉钉默认身份更新
    // --------------------------------------------------------

    else if (eventType == "dingtalk_identity_updated") {
        if (ui.dingtalkUserIdInput) {
            ui.dingtalkUserIdInput->setText(
                event.value("dingtalk_user_id").toString()
            );
        }

        if (ui.dingtalkDeptIdInput) {
            const int deptId =
                event.value("dingtalk_dept_id").toInt(0);

            ui.dingtalkDeptIdInput->setText(
                deptId > 0
                    ? QString::number(deptId)
                    : QString()
            );
        }
    }

    // --------------------------------------------------------
    // 1. 连接建立
    // --------------------------------------------------------

    else if (eventType == "connected") {
        state.connected = true;
        state.userId = event.value("user_id").toInt(0);
        state.model = event.value("model").toString();
        state.historyBusy = false;
        state.authBusy = false;
        state.accountBusy = false;

        // UI-only：连接成功后自动收起连接设置弹窗。
        if (ui.connectionDialog) {
            ui.connectionDialog->hide();
        }
        state.currentConversationId =
            event.value("conversation_id").toString();
        state.currentConversationTitle =
            event.value("title").toString("新对话");

        if (ui.dingtalkUserIdInput) {
            ui.dingtalkUserIdInput->setText(
                event.value("dingtalk_user_id").toString()
            );
        }

        if (ui.dingtalkDeptIdInput) {
            const int deptId =
                event.value("dingtalk_dept_id").toInt(0);

            ui.dingtalkDeptIdInput->setText(
                deptId > 0
                    ? QString::number(deptId)
                    : QString()
            );
        }

        const int accountId =
            event.value("account_id").toInt(0);

        if (accountId > 0) {
            state.loggedIn = true;
            state.accountId = accountId;
            state.accountEmail = event.value("email").toString();
            state.accountUsername =
                event.value("username").toString();
        }

        if (ui.connectButton) {
            ui.connectButton->setEnabled(false);
        }

        if (ui.disconnectButton) {
            ui.disconnectButton->setEnabled(true);
        }

        if (ui.sendButton) {
            ui.sendButton->setEnabled(true);
        }

        // 模型连接成功，恢复输入与传图。
        if (ui.messageInput) {
            ui.messageInput->setEnabled(true);
            ui.messageInput->setPlaceholderText(
                "输入消息……（Enter 发送，Ctrl+Enter 换行）"
            );
        }

        if (ui.attachButton) {
            ui.attachButton->setEnabled(true);
        }

        setAccountLabel(ui, state);
        setCurrentConversationLabel(ui, state);
        setHistoryControlsEnabled(ui, state);
        setAuthControlsEnabled(ui, state);
        setAccountControlsEnabled(ui, state);
        showChatPage(ui);

        const QString name = state.accountUsername.isEmpty()
            ? state.accountEmail
            : state.accountUsername;

        appendChatNotice(
            ui,
            state,
            QString("已连接后端，账号=%1，模型=%2")
                .arg(name)
                .arg(state.model),
            themeColors(currentTheme()).accentHover
        );
    }

    // --------------------------------------------------------
    // 2. 连接失败
    // --------------------------------------------------------

    else if (eventType == "connect_failed") {
        const QString message =
            event.value("message").toString();

        state.authBusy = false;

        // 账号仍登录时保留历史列表和当前查看的对话。
        setBackendUiDisconnected(ui, state, true);
        setAuthControlsEnabled(ui, state);

        if (state.loggedIn) {
            appendChatNotice(
                ui,
                state,
                "连接失败：" + message,
                themeColors(currentTheme()).error
            );
        } else {
            setAuthStatus(ui, "连接失败：" + message);
            showAuthPage(ui);
        }
    }

    // --------------------------------------------------------
    // 3. 连接断开
    // --------------------------------------------------------

    else if (eventType == "disconnected") {
        // 模型会话结束，但账号仍登录，历史仍可浏览。
        setBackendUiDisconnected(ui, state, true);

        appendChatNotice(
            ui,
            state,
            "已断开模型连接，可重新输入 sk-key 连接",
            themeColors(currentTheme()).textMuted
        );
    }

    // --------------------------------------------------------
    // 4. 模型开始生成回答
    // --------------------------------------------------------

    else if (eventType == "response_started") {
        if (ui.sendButton) {
            ui.sendButton->setEnabled(false);
        }

        beginAssistant(ui.chatView, state);
        setHistoryControlsEnabled(ui, state);
        setAccountControlsEnabled(ui, state);
    }

    // --------------------------------------------------------
    // 5. 接收模型流式文本片段
    // --------------------------------------------------------

    else if (eventType == "response_delta") {
        const int eventUserId =
            event.value("user_id").toInt(-1);

        if (eventUserId != state.userId) {
            return;
        }

        if (!state.assistantActive) {
            beginAssistant(ui.chatView, state);
        }

        state.assistantText += event.value("text").toString();

        scheduleAssistantRender(ui.chatView, state);
    }

    // --------------------------------------------------------
    // 6. 模型回答完成
    // --------------------------------------------------------

    else if (eventType == "response_done") {
        // 以完整文本为准做最后一次渲染。
        // finalizeAssistant 会清空 assistantText，所以这里先保存一份，
        // 供后面的 displayMessages 主题重绘使用。
        const QString finalText =
            event.value("text").toString();

        state.assistantText = finalText;

        if (state.renderTimer) {
            state.renderTimer->stop();
        }
        state.renderDirty = false;

        // usage 直接画在助手卡片内部，避免单独一行飘在消息流里。
        renderAssistant(
            ui.chatView,
            state,
            event.value("usage").toObject()
        );

        finalizeAssistant(ui.chatView, state);

        if (ui.engineStatusLabel) {
            ui.engineStatusLabel->clear();
            ui.engineStatusLabel->hide();
        }

        // UI-only：记录本轮助手回答，供主题切换时本地重绘。
        {
            const QJsonObject usage =
                event.value("usage").toObject();

            QJsonObject record;
            record.insert("role", "assistant");
            record.insert("content", finalText);

            if (!usage.isEmpty()) {
                record.insert("usage", usage);
            }

            state.displayMessages.append(record);
        }

        setHistoryControlsEnabled(ui, state);
        setAccountControlsEnabled(ui, state);

        if (state.connected && ui.sendButton) {
            ui.sendButton->setEnabled(true);
        }
    }

    // --------------------------------------------------------
    // 6.5 多模态请求回执（联调阶段只确认收到）
    // --------------------------------------------------------

    else if (eventType == "multimodal_hybrid_received") {
        state.historyBusy = false;

        const int textLength =
            event.value("text_length").toInt(0);
        const int imageCount =
            event.value("image_count").toInt(0);
        const int totalBytes =
            event.value("total_bytes").toInt(0);

        appendChatNotice(
            ui,
            state,
            QString(
                "后端已收到多模态请求：文本 %1 字，"
                "图片 %2 张，共 %3 KB"
            )
                .arg(textLength)
                .arg(imageCount)
                .arg((totalBytes + 1023) / 1024),
            themeColors(currentTheme()).accentHover
        );

        if (state.connected && ui.sendButton) {
            ui.sendButton->setEnabled(true);
        }
    }

    // --------------------------------------------------------
    // 7. 后端或模型请求发生错误
    // --------------------------------------------------------

    else if (eventType == "error") {
        state.historyBusy = false;
        state.accountBusy = false;

        if (ui.engineStatusLabel) {
            ui.engineStatusLabel->clear();
            ui.engineStatusLabel->hide();
        }

        appendChatError(
            ui.chatView,
            state,
            event.value("message").toString()
        );

        setHistoryControlsEnabled(ui, state);
        setAccountControlsEnabled(ui, state);

        if (state.connected && ui.sendButton) {
            ui.sendButton->setEnabled(true);
        }
    }

    // --------------------------------------------------------
    // 8. 历史会话列表
    // --------------------------------------------------------

    else if (eventType == "history_list_result") {
        state.historyBusy = false;

        populateConversationList(
            ui,
            state,
            event.value("conversations").toArray()
        );

        setCurrentConversationLabel(ui, state);
        setHistoryControlsEnabled(ui, state);

        if (state.connected && !state.assistantActive && ui.sendButton) {
            ui.sendButton->setEnabled(true);
        }
    }

    // --------------------------------------------------------
    // 9. 历史会话载入 / 新建完成
    // --------------------------------------------------------

    else if (eventType == "history_loaded") {
        state.historyBusy = false;
        state.currentConversationId =
            event.value("conversation_id").toString();
        state.currentConversationTitle =
            event.value("title").toString("新对话");

        renderHistoryMessages(
            ui,
            state,
            event.value("messages").toArray()
        );

        if (ui.conversationList) {
            QListWidgetItem *item = findConversationItem(
                ui.conversationList,
                state.currentConversationId
            );

            if (item) {
                ui.conversationList->setCurrentItem(item);
                ui.conversationList->scrollToItem(item);
            } else {
                ui.conversationList->clearSelection();
                ui.conversationList->setCurrentItem(nullptr);
            }
        }

        setCurrentConversationLabel(ui, state);
        setHistoryControlsEnabled(ui, state);

        if (state.connected && ui.sendButton) {
            ui.sendButton->setEnabled(true);
        }
    }

    // --------------------------------------------------------
    // 10. 历史会话保存完成
    // --------------------------------------------------------

    else if (eventType == "history_saved") {
        const QJsonObject conversation =
            event.value("conversation").toObject();

        state.historyBusy = false;

        if (!conversation.isEmpty()) {
            upsertConversationItem(ui, conversation);

            const QString conversationId =
                conversation.value("conversation_id").toString();
            const QString title =
                conversation.value("title").toString();

            if (!conversationId.isEmpty()) {
                state.currentConversationId = conversationId;
            }

            if (!title.isEmpty()) {
                state.currentConversationTitle = title;
            }
        }

        setCurrentConversationLabel(ui, state);
        setHistoryControlsEnabled(ui, state);

        if (state.connected && !state.assistantActive && ui.sendButton) {
            ui.sendButton->setEnabled(true);
        }
    }

    // --------------------------------------------------------
    // 10.5 历史会话删除完成
    // --------------------------------------------------------

    else if (eventType == "history_deleted") {
        state.historyBusy = false;

        const QString conversationId =
            event.value("conversation_id").toString();
        const QJsonObject newConversation =
            event.value("new_conversation").toObject();

        if (ui.conversationList && !conversationId.isEmpty()) {
            QListWidgetItem *item = findConversationItem(
                ui.conversationList,
                conversationId
            );

            if (item) {
                delete ui.conversationList->takeItem(
                    ui.conversationList->row(item)
                );
            }
        }

        const bool deletedCurrent =
            !conversationId.isEmpty()
            && conversationId == state.currentConversationId;

        if (!newConversation.isEmpty()) {
            // 删除的是服务端当前会话，UserSession 已重置为
            // 一个新的空会话，客户端同步切换。
            resetAssistantRenderState(state);
            resetToolRenderState(state);

            state.currentConversationId = newConversation
                .value("conversation_id")
                .toString();
            state.currentConversationTitle = newConversation
                .value("title")
                .toString("新对话");

            if (ui.chatView) {
                ui.chatView->clear();
            }

            state.displayMessages = QJsonArray();

            if (ui.conversationList) {
                ui.conversationList->clearSelection();
                ui.conversationList->setCurrentItem(nullptr);
            }

            appendChatNotice(
                ui,
                state,
                "已删除当前对话，已切换到新对话",
                themeColors(currentTheme()).accentHover
            );
        } else if (deletedCurrent) {
            // 未连接模型时删除当前正在查看的对话。
            resetAssistantRenderState(state);
            resetToolRenderState(state);

            state.currentConversationId.clear();
            state.currentConversationTitle.clear();

            if (ui.chatView) {
                ui.chatView->clear();
            }

            state.displayMessages = QJsonArray();

            if (ui.conversationList) {
                ui.conversationList->clearSelection();
                ui.conversationList->setCurrentItem(nullptr);
            }

            appendChatNotice(
                ui,
                state,
                "已删除对话",
                themeColors(currentTheme()).textMuted
            );
        } else {
            appendChatNotice(
                ui,
                state,
                "已删除对话",
                themeColors(currentTheme()).textMuted
            );
        }

        setCurrentConversationLabel(ui, state);
        setHistoryControlsEnabled(ui, state);

        if (state.connected && !state.assistantActive && ui.sendButton) {
            ui.sendButton->setEnabled(true);
        }
    }

    // --------------------------------------------------------
    // 11. 历史会话操作失败
    // --------------------------------------------------------

    else if (eventType == "history_error") {
        state.historyBusy = false;

        appendChatNotice(
            ui,
            state,
            "历史会话：" + event.value("message").toString(),
            themeColors(currentTheme()).error
        );

        // 加载失败时把列表选中项恢复到当前会话
        if (ui.conversationList) {
            QListWidgetItem *current = findConversationItem(
                ui.conversationList,
                state.currentConversationId
            );

            if (current) {
                ui.conversationList->setCurrentItem(current);
                ui.conversationList->scrollToItem(current);
            } else {
                ui.conversationList->clearSelection();
                ui.conversationList->setCurrentItem(nullptr);
            }
        }

        setHistoryControlsEnabled(ui, state);

        if (state.connected && !state.assistantActive && ui.sendButton) {
            ui.sendButton->setEnabled(true);
        }
    }

    // --------------------------------------------------------
    // 12. 钉钉审批待办通知
    // --------------------------------------------------------

    else if (eventType == "approval_notification"
             || eventType == "approval_notification_summary") {
        const int accountId = event.value("account_id").toInt(0);
        const bool summary =
            eventType == "approval_notification_summary";
        const bool accountMatches =
            accountId <= 0
            || state.accountId <= 0
            || accountId == state.accountId;

        if (state.loggedIn && accountMatches && ui.chatView) {
            QString text = event.value("text").toString().trimmed();

            if (text.isEmpty()) {
                const int count = event.value("count").toInt(0);
                const QString title =
                    event.value("title").toString().trimmed();
                const QString changeLabel =
                    event.value("change_label").toString().trimmed();

                if (summary && count > 0) {
                    text = QString("有 %1 条新审批").arg(count);
                } else if (!changeLabel.isEmpty()
                           && !title.isEmpty()) {
                    text = changeLabel + "：" + title;
                } else if (!title.isEmpty()) {
                    text = title;
                } else if (!changeLabel.isEmpty()) {
                    text = changeLabel;
                }
            }

            if (!text.isEmpty()) {
                showApprovalNotificationBubble(
                    ui.chatView,
                    text,
                    summary
                );
            }
        }
    }

    // --------------------------------------------------------
    // 13. 其他暂未处理的事件
    // --------------------------------------------------------

    else {
        fprintf(
            stdout,
            "[Harness] Unknown event: %s\n",
            eventType.toUtf8().constData()
        );

        fflush(stdout);
    }
}
