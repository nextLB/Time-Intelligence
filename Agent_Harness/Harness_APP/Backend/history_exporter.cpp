#include "history_exporter.h"

#include <QByteArray>
#include <QDateTime>
#include <QJsonArray>
#include <QJsonDocument>
#include <QJsonValue>
#include <QSaveFile>
#include <QStringList>

#include <utility>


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
