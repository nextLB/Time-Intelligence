
// ============================================================
// Agent Harness V1.0 程序入口
//
// 只负责：初始化应用、应用主题、创建窗口与后端控制器、
// 绑定界面控件、进入 Qt 事件循环。
// ============================================================

#include <QApplication>
#include <QCoreApplication>
#include <QIcon>

#include "Backend/backend_controller.h"
#include "main_window.h"
#include "ui_theme.h"


int main(int argc, char *argv[])
{
    QApplication app(argc, argv);

    app.setApplicationName("Agent Harness V1.0");
    app.setOrganizationName("PersonalProjects");
    app.setWindowIcon(QIcon(":/resources/1.png"));

    // 启动时读取上次保存的主题（暗夜/白昼），默认暗夜。
    applyTheme(app, loadThemeSetting());

    MainWindow window;

    BackendController controller(
        // "127.0.0.1",
        "218.94.152.6",
        // 9000,
        20001,
        &window
    );

    controller.bindUi(window.uiRefs());

    QObject::connect(
        &app,
        &QCoreApplication::aboutToQuit,
        &controller,
        [&controller]() {
            controller.disconnectFromHost();
        }
    );

    window.show();

    return app.exec();
}
