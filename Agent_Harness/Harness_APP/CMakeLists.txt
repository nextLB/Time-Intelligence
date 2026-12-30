
cmake_minimum_required(VERSION 3.21)

# ==================================================
# 版本信息：唯一来源是 version/harness_version_info.json
# ==================================================
set(HARNESS_VERSION_FILE
    "${CMAKE_CURRENT_SOURCE_DIR}/version/harness_version_info.json"
)

if(NOT EXISTS "${HARNESS_VERSION_FILE}")
    message(FATAL_ERROR
        "找不到版本文件：${HARNESS_VERSION_FILE}")
endif()

file(READ "${HARNESS_VERSION_FILE}" HARNESS_VERSION_JSON)

string(JSON HARNESS_PRODUCT_NAME
    GET "${HARNESS_VERSION_JSON}" ProductName)
string(JSON HARNESS_SHORT_NAME
    GET "${HARNESS_VERSION_JSON}" ShortName)
string(JSON HARNESS_VERSION
    GET "${HARNESS_VERSION_JSON}" Version)
string(JSON HARNESS_ANDROID_VERSION_CODE
    GET "${HARNESS_VERSION_JSON}" AndroidVersionCode)
string(JSON HARNESS_ANDROID_PACKAGE_NAME
    GET "${HARNESS_VERSION_JSON}" AndroidPackageName)
string(JSON HARNESS_SETTINGS_APP_NAME
    GET "${HARNESS_VERSION_JSON}" SettingsAppName)

string(REGEX REPLACE "^[vV]" ""
    HARNESS_VERSION_NUMBER "${HARNESS_VERSION}")

project(HarnessAppV1
    VERSION "${HARNESS_VERSION_NUMBER}"
    LANGUAGES CXX)

# 版本 JSON 修改后自动重新运行 CMake
set_property(DIRECTORY APPEND PROPERTY
    CMAKE_CONFIGURE_DEPENDS
    "${HARNESS_VERSION_FILE}")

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
if(WIN32 AND NOT ANDROID)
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
    client_config.h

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
    Backend/backend_approval_notification.cpp
    Backend/backend_approval_notification.h
    Backend/backend_work_order.cpp
    Backend/backend_work_order.h

    # App 内钉钉信箱（审批提醒持久化消息）
    Backend/backend_mailbox.cpp
    Backend/backend_mailbox.h
    Backend/backend_renderer.cpp
    Backend/backend_renderer.h
    Backend/backend_controller.cpp
    Backend/backend_controller.h

    # 客户端辅助功能（本地账号记忆 / 历史列表 / 历史导出）
    Backend/backend_tools.cpp
    Backend/backend_tools.h

    # 文件附件（PDF 上传）
    Backend/backend_file_attachments.cpp
    Backend/backend_file_attachments.h

    # JSONL 解析（Backend 传输层使用）
    jsonl_parser.cpp
    jsonl_parser.h

    # 本地工具执行
    local_tools.cpp
    local_tools.h

    # 资源文件（窗口图标等）
    resources.qrc
)

# ==================================================
# Windows 可执行文件图标（嵌入 PE 资源）
#
# 不新增源码文件：配置阶段在 build 目录生成临时 .rc，
# 把 resources/Time-Intelligence.ico 编进 main.exe。
# ==================================================
if(WIN32)
    enable_language(RC)

    set(HARNESS_ICON_RC
        "${CMAKE_CURRENT_BINARY_DIR}/harness_app_icon.rc")

    file(WRITE "${HARNESS_ICON_RC}"
        "IDI_ICON1 ICON \"${CMAKE_CURRENT_SOURCE_DIR}/resources/Time-Intelligence.ico\"\n")

    target_sources(main PRIVATE "${HARNESS_ICON_RC}")

    set_property(DIRECTORY APPEND PROPERTY CMAKE_CONFIGURE_DEPENDS
        "${CMAKE_CURRENT_SOURCE_DIR}/resources/Time-Intelligence.ico"
    )
endif()

# 由 version/harness_version_info.json 生成 C++ 版本头文件
configure_file(
    "${CMAKE_CURRENT_SOURCE_DIR}/version/harness_version.h.in"
    "${CMAKE_CURRENT_BINARY_DIR}/harness_version.h"
    @ONLY
)

# 让 main.cpp 可以使用 "Backend/backend_controller.h"，
# 同时让 Backend 内部可以包含根目录的 main_window.h / local_tools.h。
target_include_directories(main
    PRIVATE
        ${CMAKE_CURRENT_SOURCE_DIR}
        ${CMAKE_CURRENT_BINARY_DIR}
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
    # ==================================================
    # Android 应用图标
    #
    # 不新增源码文件：配置阶段用 Python + Pillow 从
    # resources/Time-Intelligence.ico 生成各密度 launcher PNG
    # 到 build 目录，再作为自定义 Android 资源打包。
    # ==================================================
    find_package(Python3 COMPONENTS Interpreter REQUIRED)

    set(HARNESS_ANDROID_RES_DIR
        "${CMAKE_CURRENT_BINARY_DIR}/harness_android_res")

    set(HARNESS_ICON_PYTHON_CODE "
from pathlib import Path
import sys

from PIL import Image

ico_path = Path(sys.argv[1])
out_dir = Path(sys.argv[2])

sizes = [
    ('mdpi', 48),
    ('hdpi', 72),
    ('xhdpi', 96),
    ('xxhdpi', 144),
    ('xxxhdpi', 192),
]

with Image.open(ico_path) as source:
    if hasattr(source, 'ico'):
        source.size = max(source.ico.sizes())
    image = source.convert('RGBA')

if image.width != image.height:
    raise SystemExit('图标源不是正方形，请先重新生成 Time-Intelligence.ico')

for density, size in sizes:
    target_dir = out_dir / 'res' / ('mipmap-' + density)
    target_dir.mkdir(parents=True, exist_ok=True)
    image.resize((size, size), Image.Resampling.LANCZOS).save(
        target_dir / 'ic_launcher.png', format='PNG')
")

    execute_process(
        COMMAND "${Python3_EXECUTABLE}" -c "${HARNESS_ICON_PYTHON_CODE}"
                "${CMAKE_CURRENT_SOURCE_DIR}/resources/Time-Intelligence.ico"
                "${HARNESS_ANDROID_RES_DIR}"
        RESULT_VARIABLE HARNESS_ICON_RESULT
    )

    if(NOT HARNESS_ICON_RESULT EQUAL 0)
        message(FATAL_ERROR
            "生成 Android 图标失败：请确认当前 Python 环境已安装 Pillow"
            "（先 conda activate Agent 再运行打包脚本）。")
    endif()

    set_property(DIRECTORY APPEND PROPERTY CMAKE_CONFIGURE_DEPENDS
        "${CMAKE_CURRENT_SOURCE_DIR}/resources/Time-Intelligence.ico"
    )

    set_target_properties(main PROPERTIES
        # 包名/版本号在 version/harness_version_info.json 中修改
        QT_ANDROID_PACKAGE_NAME
            "${HARNESS_ANDROID_PACKAGE_NAME}"
        QT_ANDROID_APP_NAME
            "${HARNESS_PRODUCT_NAME}"
        QT_ANDROID_VERSION_CODE
            ${HARNESS_ANDROID_VERSION_CODE}
        QT_ANDROID_VERSION_NAME
            "${HARNESS_VERSION_NUMBER}"
        QT_ANDROID_PACKAGE_SOURCE_DIR
            "${HARNESS_ANDROID_RES_DIR}"
        QT_ANDROID_APP_ICON
            "@mipmap/ic_launcher"
    )

    # 允许应用通过 TCP 连接 PC 上的引擎
    qt_add_android_permission(main
        NAME android.permission.INTERNET
    )
endif()
