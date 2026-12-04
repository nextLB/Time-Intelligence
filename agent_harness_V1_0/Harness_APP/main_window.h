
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
    QPushButton *connectButton = nullptr;
    QPushButton *disconnectButton = nullptr;
    QPushButton *sendButton = nullptr;
    QLabel *userIdLabel = nullptr;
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
    void updateResponsiveLayout();
    void applyConnectionLayout(bool compact);

    BackendUiRefs m_ui;

    QVBoxLayout *m_rootLayout = nullptr;
    QVBoxLayout *m_homeLayout = nullptr;
    QBoxLayout *m_mainLayout = nullptr;
    QGridLayout *m_connectionLayout = nullptr;
    QWidget *m_historyPanel = nullptr;
    QWidget *m_authCard = nullptr;

    bool m_compact = false;
    bool m_layoutApplied = false;
};

#endif // MAIN_WINDOW_H
