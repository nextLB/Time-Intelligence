
#ifndef MAIN_WINDOW_H
#define MAIN_WINDOW_H

#include <QMainWindow>

class QBoxLayout;
class QDialog;
class QGridLayout;
class QLabel;
class QLineEdit;
class QListWidget;
class QPlainTextEdit;
class QPushButton;
class QResizeEvent;
class QStackedWidget;
class QTextEdit;
class QVBoxLayout;
class QWidget;


// 界面控件的引用集合，供控制器绑定和事件处理使用
struct BackendUiRefs {
    QLineEdit *skKeyInput = nullptr;
    QPushButton *loadKeyButton = nullptr;
    QPushButton *connectButton = nullptr;
    QPushButton *disconnectButton = nullptr;
    QPushButton *sendButton = nullptr;
    QLabel *userIdLabel = nullptr;

    // 手机顶栏中间的状态标签（显示用户名/模型，不额外占高度）
    QLabel *phoneStatusLabel = nullptr;
    QPlainTextEdit *messageInput = nullptr;
    QTextEdit *chatView = nullptr;

    // 多模态图片附件
    QPushButton *attachButton = nullptr;
    QWidget *attachmentBar = nullptr;

    // 左侧历史会话栏
    QPushButton *newConversationButton = nullptr;
    QPushButton *refreshHistoryButton = nullptr;
    QPushButton *saveConversationButton = nullptr;
    QLabel *currentConversationLabel = nullptr;
    QListWidget *conversationList = nullptr;

    // 登录 / 注册页与主界面页
    QStackedWidget *pages = nullptr;
    QWidget *authPage = nullptr;
    QWidget *chatPage = nullptr;

    QLineEdit *loginAccountInput = nullptr;
    QLineEdit *loginPasswordInput = nullptr;
    QPushButton *loginButton = nullptr;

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
    //   Desktop —— Windows 正常窗口，左侧历史 + 右侧聊天
    //   Compact —— Windows 窄窗口 / 平板，左右布局但历史栏更窄
    //   Phone   —— 手机，隐藏标题栏和连接面板，历史栏全屏切换
    enum class LayoutMode
    {
        Desktop,
        Compact,
        Phone
    };

    void updateResponsiveLayout();
    void applyConnectionLayout(bool compact);
    void applyLayoutMode(LayoutMode mode);

    // 手机模式下的聊天/历史区域切换
    void showPhoneChatArea();
    void showPhoneHistoryArea();
    void togglePhoneHistory();

    // 手机模式下连接面板的显示/隐藏
    void setConnectionPanelVisible(bool visible);
    void toggleConnectionPanel();

    // 更新手机顶栏按钮文字（历史/返回、设置/收起）
    void updateChatTopBar();

    BackendUiRefs m_ui;

    QVBoxLayout *m_rootLayout = nullptr;
    QVBoxLayout *m_homeLayout = nullptr;
    QBoxLayout *m_mainLayout = nullptr;
    QGridLayout *m_connectionLayout = nullptr;

    QWidget *m_titleBar = nullptr;
    QWidget *m_chatTopBar = nullptr;
    QWidget *m_connectionPanel = nullptr;
    QWidget *m_homeCanvas = nullptr;
    QWidget *m_historyPanel = nullptr;
    QWidget *m_authCard = nullptr;

    QVBoxLayout *m_composerLayout = nullptr;
    QBoxLayout *m_composerRow = nullptr;
    QPlainTextEdit *m_messageInput = nullptr;
    QDialog *m_profileDialog = nullptr;

    QPushButton *m_historyToggleButton = nullptr;
    QPushButton *m_connectionToggleButton = nullptr;

    LayoutMode m_layoutMode = LayoutMode::Desktop;
    bool m_phoneHistoryVisible = false;
    bool m_connectionPanelVisible = true;
    bool m_layoutApplied = false;
};

#endif // MAIN_WINDOW_H
