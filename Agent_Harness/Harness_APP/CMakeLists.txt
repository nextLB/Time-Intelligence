
cmake_minimum_required(VERSION 3.21)

project(HarnessAppV1 VERSION 1.0 LANGUAGES CXX)

# C++ 标准
set(CMAKE_CXX_STANDARD 17)
set(CMAKE_CXX_STANDARD_REQUIRED ON)

# ==================================================
# Qt6 安装路径
#
# Windows 桌面构建沿用原来的固定路径。
# Android 构建由 Qt for Android kit 的 toolchain 决定 Qt,
# 不能再把 mingw_64 放进 CMAKE_PREFIX_PATH,
# 否则可能误用主机版 Qt 导致架构混用。
# ==================================================
if(NOT ANDROID)
    list(PREPEND CMAKE_PREFIX_PATH
        "D:/Qt6/6.12.1/mingw_64"
    )
endif()

# Qt 自动化处理
set(CMAKE_AUTOMOC ON)
set(CMAKE_AUTOUIC OFF)
set(CMAKE_AUTORCC ON)

# 查找 Qt6
find_package(Qt6 REQUIRED COMPONENTS Widgets Network)

# 创建可执行程序
#
# Android 上 qt_add_executable 会创建 MODULE 目标并完成
# APK 打包所需的 finalization；普通 add_executable 无法
# 生成正确的 Android APK 目标。
# Windows 桌面构建中它等价于原来的 add_executable。
qt_add_executable(main
    main.cpp

    # 主窗口
    main_window.cpp
    main_window.h

    # 深色主题
    ui_theme.cpp
    ui_theme.h

    # ==================================================
    # Backend：客户端与后端引擎交互的全部实现
    #
    # 四个模块、八个文件：
    #   backend_transport      TCP / JSONL / 上行协议构造
    #   backend_event_handler  BackendState / 界面状态 / 事件分发
    #   backend_renderer       Markdown / 聊天区 / 历史栏 / 工具块渲染
    #   backend_controller     动作编排 / 图片附件 / 工具桥接
    # ==================================================
    Backend/backend_transport.cpp
    Backend/backend_transport.h
    Backend/backend_event_handler.cpp
    Backend/backend_event_handler.h
    Backend/backend_renderer.cpp
    Backend/backend_renderer.h
    Backend/backend_controller.cpp
    Backend/backend_controller.h

    # 本地账号记忆（Windows DPAPI 加密密码）
    Backend/saved_accounts.cpp
    Backend/saved_accounts.h

    # 历史会话列表（每条右侧“...”菜单）
    Backend/conversation_list.cpp
    Backend/conversation_list.h

    # 历史会话导出（Markdown / JSON）
    Backend/history_exporter.cpp
    Backend/history_exporter.h

    # JSONL 解析（Backend 传输层使用）
    jsonl_parser.cpp
    jsonl_parser.h

    # 本地工具执行
    local_tools.cpp
    local_tools.h

    # 资源文件（窗口图标等）
    resources.qrc
)

# 让 main.cpp 可以使用 "Backend/backend_controller.h"，
# 同时让 Backend 内部可以包含根目录的 main_window.h / local_tools.h。
target_include_directories(main
    PRIVATE ${CMAKE_CURRENT_SOURCE_DIR}
)

# 链接 Qt6
target_link_libraries(main
    PRIVATE Qt6::Widgets Qt6::Network
)

# Windows 本地账号记忆使用 DPAPI 加密密码
if(WIN32)
    target_link_libraries(main PRIVATE crypt32)
endif()


# ==================================================
# Android 应用信息（仅 Android 构建生效）
# ==================================================
if(ANDROID)
    set_target_properties(main PROPERTIES
        # 上架/分发前建议改成自己的唯一包名
        QT_ANDROID_PACKAGE_NAME "com.example.agentharness"
        QT_ANDROID_APP_NAME "Agent Harness"
        QT_ANDROID_VERSION_CODE 1
        QT_ANDROID_VERSION_NAME "1.0"
    )

    # 允许应用通过 TCP 连接 PC 上的引擎
    qt_add_android_permission(main
        NAME android.permission.INTERNET
    )
endif()
