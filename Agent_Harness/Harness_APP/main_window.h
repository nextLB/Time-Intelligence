
#ifndef MAIN_WINDOW_H
#define MAIN_WINDOW_H

#include <QMainWindow>
#include <QPushButton>

class QAction;
class QActionGroup;
class QBoxLayout;
class QCheckBox;
class QComboBox;
class QDialog;
class QLabel;
class QLineEdit;
class QListWidget;
class QMenu;
class QPaintEvent;
class QPlainTextEdit;
class QProgressBar;
class QResizeEvent;
class QStackedWidget;
class QTextEdit;
class QToolButton;
class QVBoxLayout;
class QWidget;


// 带未读角标的按钮：按钮文字保持不变，
// 未读数 > 0 时在右上角绘制红色数字角标。
class BadgeButton : public QPushButton
{
public:
    explicit BadgeButton(
        const QString &text,
        QWidget *parent = nullptr
    );

    void setBadgeCount(int count);
    int badgeCount() const;

protected:
    void paintEvent(QPaintEvent *event) override;

private:
    int m_badgeCount = 0;
};


// 界面控件的引用集合，供控制器绑定和事件处理使用
struct BackendUiRefs {
    QLineEdit *skKeyInput = nullptr;

    // 连接设置中的钉钉默认身份（可为空）
    QLineEdit *dingtalkUserIdInput = nullptr;
    QLineEdit *dingtalkDeptIdInput = nullptr;

    QPushButton *loadKeyButton = nullptr;
    QPushButton *connectButton = nullptr;
    QPushButton *disconnectButton = nullptr;
    QPushButton *sendButton = nullptr;
    QLabel *userIdLabel = nullptr;
    QLabel *accountAvatarLabel = nullptr;

    // 手机顶栏中间的状态标签（显示用户名/模型，不额外占高度）
    QLabel *phoneStatusLabel = nullptr;
    QPlainTextEdit *messageInput = nullptr;
    QLabel *engineStatusLabel = nullptr;
    QTextEdit *chatView = nullptr;

    // 多模态图片附件
    QPushButton *attachButton = nullptr;
    QWidget *attachmentBar = nullptr;
    QWidget *attachmentScroll = nullptr;

    // 文件附件与上传进度
    QWidget *fileAttachmentBar = nullptr;
    QWidget *fileAttachmentScroll = nullptr;
    QWidget *uploadProgressRow = nullptr;
    QLabel *uploadFileNameLabel = nullptr;
    QProgressBar *uploadProgressBar = nullptr;
    QLabel *uploadStatusLabel = nullptr;
    QPushButton *uploadCancelButton = nullptr;

    // 左侧历史会话栏
    QPushButton *newConversationButton = nullptr;
    QPushButton *workOrderButton = nullptr;
    BadgeButton *mailboxButton = nullptr;
    QPushButton *refreshHistoryButton = nullptr;
    QPushButton *saveConversationButton = nullptr;
    QLabel *currentConversationLabel = nullptr;
    QListWidget *conversationList = nullptr;

    // 登录 / 注册页与主界面页
    QStackedWidget *pages = nullptr;
    QWidget *authPage = nullptr;
    QWidget *chatPage = nullptr;

    // 已保存账号（本地账号簿）
    QComboBox *savedAccountCombo = nullptr;
    QPushButton *deleteSavedAccountButton = nullptr;
    QCheckBox *rememberPasswordCheck = nullptr;

    QLineEdit *loginAccountInput = nullptr;
    QLineEdit *loginPasswordInput = nullptr;
    QPushButton *loginButton = nullptr;
    QPushButton *forgotPasswordButton = nullptr;

    // 忘记密码 / 重置密码弹窗
    QDialog *resetPasswordDialog = nullptr;
    QLineEdit *resetEmailInput = nullptr;
    QLineEdit *resetCodeInput = nullptr;
    QPushButton *resetSendCodeButton = nullptr;
    QLineEdit *resetNewPasswordInput = nullptr;
    QLineEdit *resetConfirmPasswordInput = nullptr;
    QPushButton *resetSubmitButton = nullptr;
    QPushButton *resetCancelButton = nullptr;
    QLabel *resetStatusLabel = nullptr;

    QLineEdit *registerEmailInput = nullptr;
    QLineEdit *registerCodeInput = nullptr;
    QPushButton *sendCodeButton = nullptr;
    QLineEdit *registerUsernameInput = nullptr;
    QLineEdit *registerPasswordInput = nullptr;
    QPushButton *registerButton = nullptr;

    QLabel *authStatusLabel = nullptr;

    // 账号操作与个人信息
    QPushButton *profileButton = nullptr;
    QPushButton *logoutButton = nullptr;

    // 连接设置弹窗（原顶部连接面板）
    QDialog *connectionDialog = nullptr;
    QLabel *connectionStatusLabel = nullptr;
    QLabel *dingtalkBindingLabel = nullptr;
    QPushButton *dingtalkLoginButton = nullptr;

    // 主题切换菜单项（由 BackendController 绑定，纯 UI）
    QAction *themeNightAction = nullptr;
    QAction *themeDayAction = nullptr;

    QDialog *profileDialog = nullptr;
    QLabel *profileAccountIdLabel = nullptr;
    QLabel *profileEmailLabel = nullptr;
    QLineEdit *profileUsernameInput = nullptr;
    QPushButton *profileSaveButton = nullptr;
    QLineEdit *profileOldPasswordInput = nullptr;
    QLineEdit *profileNewPasswordInput = nullptr;
    QPushButton *profileChangePasswordButton = nullptr;
    QPushButton *profileCloseButton = nullptr;
    QLabel *profileStatusLabel = nullptr;
};


class MainWindow : public QMainWindow
{
public:
    explicit MainWindow(QWidget *parent = nullptr);

    // 获取界面控件引用
    BackendUiRefs uiRefs() const;

protected:
    void resizeEvent(QResizeEvent *event) override;

private:
    // 三档布局：
    //   Desktop —— Windows 正常窗口，左侧栏 + 右侧聊天卡片
    //   Compact —— Windows 窄窗口 / 平板，左右布局但侧栏更窄
    //   Phone   —— 手机，隐藏标题栏和连接面板，侧栏/聊天全屏切换
    enum class LayoutMode
    {
        Desktop,
        Compact,
        Phone
    };

    // 构建左侧栏顶部的菜单、连接弹窗与主题菜单
    void buildConnectionDialog();
    void buildMainMenu();
    void openConnectionDialog();
    void showMainMenu();

    void updateResponsiveLayout();
    void applyLayoutMode(LayoutMode mode);

    // 手机模式下的聊天/历史区域切换
    void showPhoneChatArea();
    void showPhoneHistoryArea();
    void togglePhoneHistory();

    // 更新手机顶栏按钮文字（历史/返回）
    void updateChatTopBar();

    BackendUiRefs m_ui;

    QVBoxLayout *m_rootLayout = nullptr;
    QVBoxLayout *m_homeLayout = nullptr;
    QBoxLayout *m_mainLayout = nullptr;

    QWidget *m_chatTopBar = nullptr;
    QWidget *m_homeCanvas = nullptr;
    QWidget *m_historyPanel = nullptr;
    QWidget *m_authCard = nullptr;

    QVBoxLayout *m_composerLayout = nullptr;
    QBoxLayout *m_composerRow = nullptr;
    QPlainTextEdit *m_messageInput = nullptr;
    QDialog *m_profileDialog = nullptr;
    QDialog *m_resetPasswordDialog = nullptr;

    QToolButton *m_menuButton = nullptr;
    QToolButton *m_phoneMenuButton = nullptr;
    QMenu *m_mainMenu = nullptr;
    QActionGroup *m_themeActionGroup = nullptr;
    QDialog *m_connectionDialog = nullptr;

    QPushButton *m_historyToggleButton = nullptr;

    LayoutMode m_layoutMode = LayoutMode::Desktop;
    bool m_phoneHistoryVisible = false;
    bool m_layoutApplied = false;
};

#endif // MAIN_WINDOW_H
