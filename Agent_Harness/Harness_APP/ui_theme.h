
#ifndef UI_THEME_H
#define UI_THEME_H

#include <QString>

class QApplication;


// ============================================================
// 界面主题
//
// 说明：
//   - Night：当前“暗夜”风格（青绿色主色）
//   - Day  ：新增“白昼”风格（DeepSeek 蓝主色）
//
// 主题只影响客户端绘制与 QSS，不涉及任何协议/业务逻辑。
// ============================================================

enum class AppTheme
{
    Night,
    Day
};


// 一套主题的颜色 token。
// 所有 QSS 与聊天区渲染都从这里取色，避免颜色散落在各处。
struct ThemeColors
{
    QString windowBg;       // 主窗口背景
    QString sidebarBg;      // 左侧栏背景
    QString surfaceBg;      // 卡片/面板背景
    QString surfaceAlt;     // 次级面板/悬停背景
    QString inputBg;        // 输入框背景
    QString border;         // 主边框
    QString borderSoft;     // 弱边框
    QString text;           // 主文字
    QString textSoft;       // 次级文字
    QString textMuted;      // 弱化文字
    QString textOnAccent;   // 主色按钮上的文字
    QString accent;         // 品牌主色
    QString accentHover;    // 主色悬停
    QString accentPressed;  // 主色按下
    QString error;          // 错误
    QString warning;        // 警告/代码高亮
    QString codeBg;         // 代码背景
    QString codeText;       // 代码文字
    QString selectionBg;    // 选中背景
    QString chatBgTop;      // 聊天卡片渐变起点
    QString chatBgBottom;   // 聊天卡片渐变终点

    // 聊天消息卡片（方案 A：QTextEdit 内的矩形消息卡片）
    QString userBubbleBg;       // 用户消息卡片背景
    QString assistantBubbleBg;  // 助手消息卡片背景
    QString toolCardBg;         // 工具调用卡片背景
    QString bubbleBorder;       // 消息卡片边框
    QString tableHeaderBg;      // Markdown 表格表头背景
    QString tableBorder;        // Markdown 表格边框
};


// 应用主题：设置 QPalette + 全局 QSS，并记录当前主题。
void applyTheme(QApplication &app, AppTheme theme);

// 兼容旧调用：等同于 applyTheme(app, AppTheme::Night)。
void applyDarkTheme(QApplication &app);

// 当前主题与指定主题的颜色表。
AppTheme currentTheme();
const ThemeColors &themeColors(AppTheme theme);

// 主题持久化（QSettings，依赖 main.cpp 中设置的 organization/app name）。
AppTheme loadThemeSetting();
void saveThemeSetting(AppTheme theme);

#endif // UI_THEME_H
