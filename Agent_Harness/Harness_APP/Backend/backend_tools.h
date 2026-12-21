#ifndef BACKEND_TOOLS_H
#define BACKEND_TOOLS_H

// ============================================================
// backend_tools.h
//
// 客户端辅助功能集合：
//   1. 历史会话导出（Markdown / JSON）；
//   2. 本地账号记忆（Windows DPAPI 加密密码）；
//   3. 历史会话列表控件（右侧“...”删除 / 导出菜单）。
//
// 本文件只包含纯客户端实现：不涉及任何网络请求，
// 也不修改 Agent 引擎协议。
// ============================================================

#include <QByteArray>
#include <QJsonObject>
#include <QList>
#include <QListWidget>
#include <QPoint>
#include <QString>

class QMouseEvent;


// ============================================================
//  一、历史会话导出
// ============================================================

// 把引擎返回的完整会话 JSON 导出为本地文件。
//
// 首版支持：
//   - Markdown (.md)
//   - JSON     (.json)
//
// 纯客户端实现，不涉及协议和后端。

enum class HistoryExportFormat
{
    Markdown,
    Json
};


// 导出单个会话；失败时通过 error 返回可读原因。
bool exportHistoryConversation(
    const QJsonObject &conversation,
    HistoryExportFormat format,
    const QString &filePath,
    QString *error
);


// 用会话标题生成安全的 Windows 文件名（不含扩展名）。
QString sanitizeHistoryFileName(const QString &title);


// ============================================================
//  二、本地账号记忆（账号簿）
// ============================================================

// 本地账号记忆（账号簿）。
//
// 职责：
//   1. 保存用户成功登录过的账号，供登录页下拉选择；
//   2. 在 Windows 上用 DPAPI 加密保存密码，其他平台只保存账号信息；
//   3. 提供新增 / 更新 / 删除 / 查询接口。
//
// 存储位置复用 QSettings（Windows 下为当前用户注册表），
// 不涉及任何网络请求，也不修改 Agent 引擎协议。

// 一条已保存的账号记录。
struct SavedAccount
{
    int accountId = 0;           // 服务端稳定的账号 ID
    QString username;            // 显示用用户名
    QString email;               // 显示用邮箱
    QString loginIdentifier;     // 上次成功登录时输入的邮箱/用户名
    QString lastLoginAt;         // ISO 8601 时间，用于排序
    bool hasPassword = false;    // 是否保存了密码密文
};


class SavedAccountStore
{
public:
    SavedAccountStore();

    // 按最近登录时间倒序返回全部账号。
    QList<SavedAccount> load() const;

    // 查找单个账号；不存在时返回 accountId = 0 的空记录。
    SavedAccount find(int accountId) const;

    // 登录 / 注册成功后保存或更新账号。
    // rememberPassword = false 时会清除该账号已保存的密码。
    bool upsertFromLogin(
        int accountId,
        const QString &username,
        const QString &email,
        const QString &loginIdentifier,
        const QString &password,
        bool rememberPassword
    );

    // 修改密码成功后，同步该账号已保存的密码。
    // 仅当账号之前就保存过密码时才更新。
    bool updatePassword(
        int accountId,
        const QString &password
    );

    // 通过邮箱验证码重置密码后，清除匹配邮箱账号的旧密码密文。
    bool clearPasswordByEmail(const QString &email);

    // 修改用户名 / 邮箱后同步显示信息（accountId 不变）。
    void updateIdentity(
        int accountId,
        const QString &username,
        const QString &email
    );

    // 删除账号及其密码密文。
    void remove(int accountId);

    // 最近一次使用的账号 ID；没有记录时返回 0。
    int lastUsedAccountId() const;
    void setLastUsed(int accountId);

    // 读取解密后的密码；没有密码或解密失败时返回空字符串。
    QString passwordFor(
        int accountId,
        bool *ok = nullptr
    ) const;

    // 当前平台是否支持安全保存密码（目前仅 Windows DPAPI）。
    static bool passwordStorageSupported();

private:
    static QByteArray protectPassword(const QByteArray &plain);
    static QByteArray unprotectPassword(const QByteArray &cipher);
};


// ============================================================
//  三、历史会话列表控件
// ============================================================

// 历史会话列表控件。
//
// 在普通 QListWidget 的基础上：
//   1. 每条会话右侧绘制一个“...”入口；
//   2. 点击“...”弹出 删除 / 导出 菜单；
//   3. 通过信号把动作交给 BackendController 处理。
//
// 不改变现有 QListWidget 的 item 文本、选中和悬停样式。

class ConversationListWidget : public QListWidget
{
    Q_OBJECT

public:
    explicit ConversationListWidget(QWidget *parent = nullptr);

signals:
    // 用户选择“删除对话”。
    void deleteRequested(const QString &conversationId);

    // 用户选择导出；format 为 "md" 或 "json"。
    void exportRequested(
        const QString &conversationId,
        const QString &format
    );

protected:
    // 点击每条右侧“...”时打开菜单，且不触发 itemClicked。
    void mousePressEvent(QMouseEvent *event) override;
    void mouseReleaseEvent(QMouseEvent *event) override;

private:
    bool isMoreArea(const QPoint &pos) const;

    void showMoreMenu(
        const QString &conversationId,
        const QPoint &globalPos
    );

    bool m_morePressed = false;
};


#endif // BACKEND_TOOLS_H
