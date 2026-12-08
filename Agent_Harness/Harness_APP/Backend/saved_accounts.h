#ifndef SAVED_ACCOUNTS_H
#define SAVED_ACCOUNTS_H

// ============================================================
// saved_accounts.h
//
// 本地账号记忆（账号簿）。
//
// 职责：
//   1. 保存用户成功登录过的账号，供登录页下拉选择；
//   2. 在 Windows 上用 DPAPI 加密保存密码，其他平台只保存账号信息；
//   3. 提供新增 / 更新 / 删除 / 查询接口。
//
// 存储位置复用 QSettings（Windows 下为当前用户注册表），
// 不涉及任何网络请求，也不修改 Agent 引擎协议。
// ============================================================

#include <QByteArray>
#include <QList>
#include <QString>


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


#endif // SAVED_ACCOUNTS_H
