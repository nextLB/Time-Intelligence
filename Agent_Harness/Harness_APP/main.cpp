
// ============================================================
// Agent Harness 程序入口
//
// 只负责：初始化应用、应用主题、创建窗口与后端控制器、
// 绑定界面控件、进入 Qt 事件循环。
// 版本号由 version/harness_version_info.json 生成。
// ============================================================

#include <QApplication>
#include <QCoreApplication>
#include <QIcon>
#include <QString>

#include "Backend/backend_controller.h"
#include "client_config.h"
#include "harness_version.h"
#include "main_window.h"
#include "ui_theme.h"


int main(int argc, char *argv[])
{
    QApplication app(argc, argv);

    // setApplicationName 决定 QSettings 的存储位置，必须保持稳定；
    // 用户看到的版本名使用 setApplicationDisplayName。
    app.setApplicationName(
        QString::fromUtf8(HARNESS_SETTINGS_APP_NAME)
    );
    app.setApplicationDisplayName(
        QString::fromUtf8(HARNESS_FULL_NAME)
    );
    app.setOrganizationName("PersonalProjects");
    app.setWindowIcon(QIcon(":/resources/Time-Intelligence.ico"));

    // 启动时读取上次保存的主题（暗夜/白昼），默认暗夜。
    applyTheme(app, loadThemeSetting());

    MainWindow window;

    // 后端地址与端口统一在 client_config.h 中配置
    // （修改后重新 CMake 构建生效）。
    BackendController controller(
        ClientConfig::kBackendHost,
        ClientConfig::kBackendPort,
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
