#include "backend_tools.h"

#include <QAction>
#include <QDateTime>
#include <QFont>
#include <QJsonArray>
#include <QJsonDocument>
#include <QJsonValue>
#include <QMenu>
#include <QMouseEvent>
#include <QPainter>
#include <QPalette>
#include <QSaveFile>
#include <QSettings>
#include <QStringList>
#include <QStyle>
#include <QStyledItemDelegate>
#include <QStyleOptionViewItem>

#include <algorithm>
#include <utility>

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


// ============================================================
//  一、历史会话导出
// ============================================================

namespace {

QString messageContentText(const QJsonValue &value)
{
    if (value.isString()) {
        return value.toString();
    }

    if (value.isArray()) {
        QStringList parts;

        for (const QJsonValue &block : value.toArray()) {
            if (block.isString()) {
                parts.append(block.toString());
            } else if (block.isObject()) {
                const QJsonObject object = block.toObject();

                if (object.value("type").toString() == "text") {
                    parts.append(
                        object.value("text").toString()
                    );
                }
            }
        }

        return parts.join(QString());
    }

    return QString();
}


QString markdownForConversation(const QJsonObject &conversation)
{
    const QString title =
        conversation.value("title").toString("未命名对话");
    const QString conversationId =
        conversation.value("conversation_id").toString();
    const QString createdAt =
        conversation.value("created_at").toString();
    const QString updatedAt =
        conversation.value("updated_at").toString();
    const QString model =
        conversation.value("model").toString();

    QString markdown;

    markdown += QString("# %1\n\n").arg(title);
    markdown += QString("- 会话 ID：`%1`\n").arg(conversationId);

    if (!createdAt.isEmpty()) {
        markdown += QString("- 创建时间：%1\n").arg(createdAt);
    }

    if (!updatedAt.isEmpty()) {
        markdown += QString("- 更新时间：%1\n").arg(updatedAt);
    }

    if (!model.isEmpty()) {
        markdown += QString("- 模型：%1\n").arg(model);
    }

    markdown += QString("- 导出时间：%1\n\n")
        .arg(QDateTime::currentDateTime().toString(Qt::ISODate));

    const QJsonArray messages =
        conversation.value("messages").toArray();

    if (messages.isEmpty()) {
        markdown += "（本对话暂无消息）\n";
        return markdown;
    }

    for (const QJsonValue &value : messages) {
        if (!value.isObject()) {
            continue;
        }

        const QJsonObject message = value.toObject();
        const QString role = message.value("role").toString();
        const QString content = messageContentText(
            message.value("content")
        );

        if (role == "user") {
            markdown += "## 用户\n\n";
        } else if (role == "assistant") {
            markdown += "## 助手\n\n";
        } else {
            markdown += QString("## %1\n\n")
                .arg(role.isEmpty() ? "消息" : role);
        }

        markdown += content;
        markdown += "\n\n";

        const QJsonObject usage =
            message.value("usage").toObject();

        if (!usage.isEmpty()) {
            markdown += QString(
                "> token 用量：prompt=%1，completion=%2，"
                "total=%3\n\n"
            )
                .arg(usage.value("prompt_tokens").toInt())
                .arg(usage.value("completion_tokens").toInt())
                .arg(usage.value("total_tokens").toInt());
        }
    }

    return markdown;
}


bool writeBytes(
    const QString &filePath,
    const QByteArray &bytes,
    QString *error
)
{
    QSaveFile file(filePath);

    if (!file.open(QIODevice::WriteOnly | QIODevice::Text)) {
        if (error) {
            *error = file.errorString();
        }
        return false;
    }

    if (file.write(bytes) != bytes.size()) {
        if (error) {
            *error = file.errorString();
        }

        file.cancelWriting();
        return false;
    }

    if (!file.commit()) {
        if (error) {
            *error = file.errorString();
        }
        return false;
    }

    return true;
}

} // namespace


bool exportHistoryConversation(
    const QJsonObject &conversation,
    HistoryExportFormat format,
    const QString &filePath,
    QString *error
)
{
    if (error) {
        error->clear();
    }

    if (filePath.isEmpty()) {
        if (error) {
            *error = "导出路径为空";
        }
        return false;
    }

    if (format == HistoryExportFormat::Json) {
        QJsonObject data = conversation;

        data.insert(
            "exported_at",
            QDateTime::currentDateTime().toString(Qt::ISODate)
        );

        const QByteArray bytes =
            QJsonDocument(data).toJson(QJsonDocument::Indented);

        return writeBytes(filePath, bytes, error);
    }

    const QString markdown =
        markdownForConversation(conversation);

    return writeBytes(filePath, markdown.toUtf8(), error);
}


QString sanitizeHistoryFileName(const QString &title)
{
    QString name;
    const QString invalid = QStringLiteral("\\/:*?\"<>|");

    for (const QChar ch : title) {
        if (ch.unicode() < 0x20 || invalid.contains(ch)) {
            name.append('_');
        } else {
            name.append(ch);
        }
    }

    name = name.trimmed();

    // Windows 不允许文件名以空格或点结尾。
    while (name.endsWith('.') || name.endsWith(' ')) {
        name.chop(1);
    }

    if (name.isEmpty()) {
        name = QStringLiteral("conversation");
    }

    return name.left(80);
}


// ============================================================
//  二、本地账号记忆（账号簿）
// ============================================================

namespace {

const char kAccountsGroup[] = "savedAccounts/accounts";
const char kLastUsedKey[] = "savedAccounts/lastUsedAccountId";
const char kVersionKey[] = "savedAccounts/version";
const char kPasswordKey[] = "password";

constexpr int kSchemaVersion = 1;

// DPAPI 的额外熵：同一台机器上不同应用之间不能互相解密。
// 注意：这是兼容标识，不要随显示版本修改，否则已有保存密码无法解密。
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


bool SavedAccountStore::clearPasswordByEmail(const QString &email)
{
    const QString target = email.trimmed();

    if (target.isEmpty()) {
        return false;
    }

    QSettings settings;
    bool changed = false;

    settings.beginGroup(QString::fromLatin1(kAccountsGroup));

    const QStringList groups = settings.childGroups();

    for (const QString &group : groups) {
        bool ok = false;
        const int accountId = group.toInt(&ok);

        if (!ok || accountId <= 0) {
            continue;
        }

        settings.beginGroup(group);

        const QString savedEmail =
            settings.value("email").toString().trimmed();

        if (savedEmail.compare(target, Qt::CaseInsensitive) == 0) {
            settings.remove(kPasswordKey);
            changed = true;
        }

        settings.endGroup();
    }

    settings.endGroup();

    if (changed) {
        settings.sync();
    }

    return changed;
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
        L"Agent Harness saved password",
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


// ============================================================
//  三、历史会话列表控件
// ============================================================

namespace {

// 右侧“...”点击区域的宽度。
constexpr int kMoreWidth = 30;

} // namespace


// ============================================================
//  列表项绘制：标题 + 右侧“...”
// ============================================================

class ConversationItemDelegate : public QStyledItemDelegate
{
public:
    explicit ConversationItemDelegate(QObject *parent = nullptr)
        : QStyledItemDelegate(parent)
    {
    }

    void paint(
        QPainter *painter,
        const QStyleOptionViewItem &option,
        const QModelIndex &index
    ) const override
    {
        QStyleOptionViewItem opt(option);

        initStyleOption(&opt, index);

        // 给右侧“...”留出固定宽度，标题超长时省略。
        const QString elided = opt.fontMetrics.elidedText(
            opt.text,
            Qt::ElideRight,
            qMax(0, opt.rect.width() - kMoreWidth)
        );

        opt.text = elided;

        QStyledItemDelegate::paint(painter, opt, index);

        const QRect moreRect(
            opt.rect.right() - kMoreWidth,
            opt.rect.top(),
            kMoreWidth,
            opt.rect.height()
        );

        QColor color = opt.palette.color(QPalette::Text);

        if (!(opt.state & QStyle::State_Enabled)) {
            color = opt.palette.color(
                QPalette::Disabled,
                QPalette::Text
            );
        } else if (opt.state & QStyle::State_Selected) {
            color = opt.palette.color(
                QPalette::HighlightedText
            );
        }

        painter->save();
        painter->setPen(color);

        QFont font = opt.font;

        font.setBold(true);
        painter->setFont(font);
        painter->drawText(
            moreRect,
            Qt::AlignCenter,
            QStringLiteral("...")
        );
        painter->restore();
    }
};


// ============================================================
//  ConversationListWidget
// ============================================================

ConversationListWidget::ConversationListWidget(QWidget *parent)
    : QListWidget(parent)
{
    setMouseTracking(true);
    setItemDelegate(
        new ConversationItemDelegate(this)
    );
}


bool ConversationListWidget::isMoreArea(const QPoint &pos) const
{
    QListWidgetItem *item = itemAt(pos);

    if (!item) {
        return false;
    }

    const QRect itemRect = visualItemRect(item);

    return itemRect.contains(pos)
        && pos.x() >= itemRect.right() - kMoreWidth;
}


void ConversationListWidget::mousePressEvent(QMouseEvent *event)
{
    if (isMoreArea(event->position().toPoint())) {
        // 消费按下事件，避免改变列表选中项。
        m_morePressed = true;
        event->accept();
        return;
    }

    m_morePressed = false;
    QListWidget::mousePressEvent(event);
}


void ConversationListWidget::mouseReleaseEvent(QMouseEvent *event)
{
    if (m_morePressed) {
        m_morePressed = false;

        if (isMoreArea(event->position().toPoint())) {
            QListWidgetItem *item =
                itemAt(event->position().toPoint());

            if (item) {
                showMoreMenu(
                    item->data(Qt::UserRole).toString(),
                    event->globalPosition().toPoint()
                );
            }
        }

        event->accept();
        return;
    }

    QListWidget::mouseReleaseEvent(event);
}


void ConversationListWidget::showMoreMenu(
    const QString &conversationId,
    const QPoint &globalPos
)
{
    if (conversationId.isEmpty()) {
        return;
    }

    QMenu menu(this);

    QAction *deleteAction =
        menu.addAction(QStringLiteral("删除对话"));

    QMenu *exportMenu =
        menu.addMenu(QStringLiteral("导出对话"));

    QAction *markdownAction = exportMenu->addAction(
        QStringLiteral("导出为 Markdown (.md)")
    );

    QAction *jsonAction = exportMenu->addAction(
        QStringLiteral("导出为 JSON (.json)")
    );

    QAction *chosen = menu.exec(globalPos);

    if (chosen == nullptr) {
        return;
    }

    if (chosen == deleteAction) {
        emit deleteRequested(conversationId);
    } else if (chosen == markdownAction) {
        emit exportRequested(
            conversationId,
            QStringLiteral("md")
        );
    } else if (chosen == jsonAction) {
        emit exportRequested(
            conversationId,
            QStringLiteral("json")
        );
    }
}
