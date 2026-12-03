
#ifndef MAIN_WINDOW_H
#define MAIN_WINDOW_H

#include <QMainWindow>

class QLabel;
class QLineEdit;
class QListWidget;
class QPlainTextEdit;
class QPushButton;
class QStackedWidget;
class QTextEdit;


// 界面控件的引用集合，供控制器绑定和事件处理使用
struct BackendUiRefs {
    QLineEdit *skKeyInput = nullptr;
    QPushButton *connectButton = nullptr;
    QPushButton *disconnectButton = nullptr;
    QPushButton *sendButton = nullptr;
    QLabel *userIdLabel = nullptr;
    QPlainTextEdit *messageInput = nullptr;
    QTextEdit *chatView = nullptr;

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
};


class MainWindow : public QMainWindow
{
public:
    explicit MainWindow(QWidget *parent = nullptr);

    // 获取界面控件引用
    BackendUiRefs uiRefs() const;

private:
    BackendUiRefs m_ui;
};

#endif // MAIN_WINDOW_H
