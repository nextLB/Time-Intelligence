
cmake_minimum_required(VERSION 3.21)

project(HarnessAppV1 VERSION 1.0 LANGUAGES CXX)

# C++ 标准
set(CMAKE_CXX_STANDARD 17)
set(CMAKE_CXX_STANDARD_REQUIRED ON)

# ==================================================
# Qt6 安装路径
# ==================================================
list(PREPEND CMAKE_PREFIX_PATH
    "D:/Qt6/6.12.1/mingw_64"
)

# Qt 自动化处理
set(CMAKE_AUTOMOC ON)
set(CMAKE_AUTOUIC OFF)
set(CMAKE_AUTORCC ON)

# 查找 Qt6
find_package(Qt6 REQUIRED COMPONENTS Widgets Network)

# 创建可执行程序
add_executable(main
    main.cpp

    # 主窗口
    main_window.cpp
    main_window.h

    # 深色主题
    ui_theme.cpp
    ui_theme.h

    # 后端控制器
    backend_controller.cpp
    backend_controller.h

    # 后端事件处理
    backend_event_handler.cpp
    backend_event_handler.h

    # JSONL 解析
    jsonl_parser.cpp
    jsonl_parser.h

    # 资源文件（窗口图标等）
    resources.qrc
)

# 链接 Qt6
target_link_libraries(main
    PRIVATE Qt6::Widgets Qt6::Network
)
