#include "saved_accounts.h"

#include <QDateTime>
#include <QSettings>
#include <QStringList>

#include <algorithm>

#if defined(Q_OS_WIN)
#  ifndef WIN32_LEAN_AND_MEAN
#    define WIN32_LEAN_AND_MEAN
#  endif
#  ifndef NOMINMAX
#    define NOMINMAX
#  endif
#  include <windows.h>
#  include <wincrypt.h>
#endif


namespace {

const char kAccountsGroup[] = "savedAccounts/accounts";
const char kLastUsedKey[] = "savedAccounts/lastUsedAccountId";
const char kVersionKey[] = "savedAccounts/version";
const char kPasswordKey[] = "password";

constexpr int kSchemaVersion = 1;

// DPAPI 的额外熵：同一台机器上不同应用之间不能互相解密。
const char kProtectEntropy[] = "AgentHarnessV1/saved-password";

QString accountGroup(int accountId)
{
    return QStringLiteral("%1/%2")
        .arg(QString::fromLatin1(kAccountsGroup))
        .arg(accountId);
}

} // namespace


SavedAccountStore::SavedAccountStore()
{
    QSettings settings;

    if (!settings.contains(QString::fromLatin1(kVersionKey))) {
        settings.setValue(
            QString::fromLatin1(kVersionKey),
            kSchemaVersion
        );
    }
}


QList<SavedAccount> SavedAccountStore::load() const
{
    QList<SavedAccount> accounts;

    QSettings settings;
    settings.beginGroup(QString::fromLatin1(kAccountsGroup));

    const QStringList groups = settings.childGroups();

    for (const QString &group : groups) {
        bool ok = false;
        const int accountId = group.toInt(&ok);

        if (!ok || accountId <= 0) {
            continue;
        }

        settings.beginGroup(group);

        SavedAccount account;

        account.accountId = accountId;
        account.username = settings.value("username").toString();
        account.email = settings.value("email").toString();
        account.loginIdentifier =
            settings.value("loginIdentifier").toString();
        account.lastLoginAt =
            settings.value("lastLoginAt").toString();
        account.hasPassword =
            !settings.value(kPasswordKey).toString().isEmpty();

        settings.endGroup();

        accounts.append(account);
    }

    settings.endGroup();

    std::sort(
        accounts.begin(),
        accounts.end(),
        [](const SavedAccount &lhs, const SavedAccount &rhs) {
            return lhs.lastLoginAt > rhs.lastLoginAt;
        }
    );

    return accounts;
}


SavedAccount SavedAccountStore::find(int accountId) const
{
    SavedAccount account;

    if (accountId <= 0) {
        return account;
    }

    QSettings settings;
    const QString group = accountGroup(accountId);

    if (!settings.contains(group + "/lastLoginAt")
        && !settings.contains(group + "/email")
        && !settings.contains(group + "/username")) {

        return account;
    }

    settings.beginGroup(group);

    account.accountId = accountId;
    account.username = settings.value("username").toString();
    account.email = settings.value("email").toString();
    account.loginIdentifier =
        settings.value("loginIdentifier").toString();
    account.lastLoginAt =
        settings.value("lastLoginAt").toString();
    account.hasPassword =
        !settings.value(kPasswordKey).toString().isEmpty();

    settings.endGroup();

    return account;
}


bool SavedAccountStore::upsertFromLogin(
    int accountId,
    const QString &username,
    const QString &email,
    const QString &loginIdentifier,
    const QString &password,
    bool rememberPassword
)
{
    if (accountId <= 0) {
        return false;
    }

    QSettings settings;
    const QString group = accountGroup(accountId);

    settings.beginGroup(group);

    settings.setValue("username", username);
    settings.setValue("email", email);

    QString identifier = loginIdentifier.trimmed();

    if (identifier.isEmpty()) {
        identifier = email.trimmed().isEmpty()
            ? username.trimmed()
            : email.trimmed();
    }

    settings.setValue("loginIdentifier", identifier);
    settings.setValue(
        "lastLoginAt",
        QDateTime::currentDateTime().toString(Qt::ISODate)
    );

    if (rememberPassword) {
        if (passwordStorageSupported() && !password.isEmpty()) {
            const QByteArray cipher = protectPassword(
                password.toUtf8()
            );

            if (!cipher.isEmpty()) {
                settings.setValue(
                    kPasswordKey,
                    QString::fromLatin1(cipher.toBase64())
                );
            }
        }
    } else {
        // 用户取消“记住密码”后，下次成功登录即清除旧密码。
        settings.remove(kPasswordKey);
    }

    settings.endGroup();

    settings.setValue(QString::fromLatin1(kLastUsedKey), accountId);
    settings.sync();

    return settings.status() == QSettings::NoError;
}


bool SavedAccountStore::updatePassword(
    int accountId,
    const QString &password
)
{
    if (accountId <= 0 || password.isEmpty()) {
        return false;
    }

    if (!passwordStorageSupported()) {
        return false;
    }

    QSettings settings;
    const QString group = accountGroup(accountId);

    // 只有之前保存过密码的账号才同步，避免用户在未勾选
    // “记住密码”时被意外保存。
    if (!settings.contains(group + "/" + kPasswordKey)) {
        return false;
    }

    const QByteArray cipher = protectPassword(password.toUtf8());

    if (cipher.isEmpty()) {
        return false;
    }

    settings.setValue(
        group + "/" + kPasswordKey,
        QString::fromLatin1(cipher.toBase64())
    );
    settings.sync();

    return settings.status() == QSettings::NoError;
}


void SavedAccountStore::updateIdentity(
    int accountId,
    const QString &username,
    const QString &email
)
{
    if (accountId <= 0) {
        return;
    }

    QSettings settings;
    const QString group = accountGroup(accountId);

    if (!settings.contains(group + "/username")
        && !settings.contains(group + "/email")) {

        return;
    }

    const QString oldUsername =
        settings.value(group + "/username").toString();
    const QString oldEmail =
        settings.value(group + "/email").toString();
    QString identifier =
        settings.value(group + "/loginIdentifier").toString();

    settings.setValue(group + "/username", username);
    settings.setValue(group + "/email", email);

    // 如果上次登录用的是用户名/邮箱，改名后同步更新，
    // 避免下次自动填充一个已经失效的登录名。
    if (identifier.isEmpty()) {
        identifier = email.trimmed().isEmpty()
            ? username.trimmed()
            : email.trimmed();
        settings.setValue(
            group + "/loginIdentifier",
            identifier
        );
    } else if (identifier == oldUsername && !username.isEmpty()) {
        settings.setValue(
            group + "/loginIdentifier",
            username
        );
    } else if (identifier == oldEmail && !email.isEmpty()) {
        settings.setValue(
            group + "/loginIdentifier",
            email
        );
    }

    settings.sync();
}


void SavedAccountStore::remove(int accountId)
{
    if (accountId <= 0) {
        return;
    }

    QSettings settings;

    settings.beginGroup(QString::fromLatin1(kAccountsGroup));
    settings.remove(QString::number(accountId));
    settings.endGroup();

    if (lastUsedAccountId() == accountId) {
        settings.remove(QString::fromLatin1(kLastUsedKey));
    }

    settings.sync();
}


int SavedAccountStore::lastUsedAccountId() const
{
    QSettings settings;

    return settings
        .value(QString::fromLatin1(kLastUsedKey), 0)
        .toInt();
}


void SavedAccountStore::setLastUsed(int accountId)
{
    QSettings settings;

    settings.setValue(
        QString::fromLatin1(kLastUsedKey),
        accountId
    );
    settings.sync();
}


QString SavedAccountStore::passwordFor(
    int accountId,
    bool *ok
) const
{
    if (ok) {
        *ok = false;
    }

    if (accountId <= 0 || !passwordStorageSupported()) {
        return QString();
    }

    QSettings settings;
    const QString encoded = settings
        .value(accountGroup(accountId) + "/" + kPasswordKey)
        .toString();

    if (encoded.isEmpty()) {
        return QString();
    }

    const QByteArray cipher = QByteArray::fromBase64(
        encoded.toLatin1()
    );
    const QByteArray plain = unprotectPassword(cipher);

    if (plain.isEmpty()) {
        return QString();
    }

    if (ok) {
        *ok = true;
    }

    return QString::fromUtf8(plain);
}


bool SavedAccountStore::passwordStorageSupported()
{
#if defined(Q_OS_WIN)
    return true;
#else
    return false;
#endif
}


QByteArray SavedAccountStore::protectPassword(
    const QByteArray &plain
)
{
#if defined(Q_OS_WIN)
    if (plain.isEmpty()) {
        return QByteArray();
    }

    DATA_BLOB input;
    input.pbData = reinterpret_cast<BYTE *>(
        const_cast<char *>(plain.constData())
    );
    input.cbData = static_cast<DWORD>(plain.size());

    QByteArray entropyBytes(kProtectEntropy);
    DATA_BLOB entropy;
    entropy.pbData = reinterpret_cast<BYTE *>(
        entropyBytes.data()
    );
    entropy.cbData = static_cast<DWORD>(entropyBytes.size());

    DATA_BLOB output = {};

    const BOOL ok = CryptProtectData(
        &input,
        L"Agent Harness V1.0 saved password",
        &entropy,
        nullptr,
        nullptr,
        CRYPTPROTECT_UI_FORBIDDEN,
        &output
    );

    if (!ok) {
        return QByteArray();
    }

    const QByteArray cipher(
        reinterpret_cast<const char *>(output.pbData),
        static_cast<int>(output.cbData)
    );

    LocalFree(output.pbData);

    return cipher;
#else
    Q_UNUSED(plain);
    return QByteArray();
#endif
}


QByteArray SavedAccountStore::unprotectPassword(
    const QByteArray &cipher
)
{
#if defined(Q_OS_WIN)
    if (cipher.isEmpty()) {
        return QByteArray();
    }

    DATA_BLOB input;
    input.pbData = reinterpret_cast<BYTE *>(
        const_cast<char *>(cipher.constData())
    );
    input.cbData = static_cast<DWORD>(cipher.size());

    QByteArray entropyBytes(kProtectEntropy);
    DATA_BLOB entropy;
    entropy.pbData = reinterpret_cast<BYTE *>(
        entropyBytes.data()
    );
    entropy.cbData = static_cast<DWORD>(entropyBytes.size());

    DATA_BLOB output = {};
    LPWSTR description = nullptr;

    const BOOL ok = CryptUnprotectData(
        &input,
        &description,
        &entropy,
        nullptr,
        nullptr,
        CRYPTPROTECT_UI_FORBIDDEN,
        &output
    );

    if (description) {
        LocalFree(description);
    }

    if (!ok) {
        return QByteArray();
    }

    const QByteArray plain(
        reinterpret_cast<const char *>(output.pbData),
        static_cast<int>(output.cbData)
    );

    LocalFree(output.pbData);

    return plain;
#else
    Q_UNUSED(cipher);
    return QByteArray();
#endif
}
