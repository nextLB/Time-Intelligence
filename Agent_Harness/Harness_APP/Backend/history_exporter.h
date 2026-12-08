#ifndef HISTORY_EXPORTER_H
#define HISTORY_EXPORTER_H

// ============================================================
// history_exporter.h
//
// 把引擎返回的完整会话 JSON 导出为本地文件。
//
// 首版支持：
//   - Markdown (.md)
//   - JSON     (.json)
//
// 纯客户端实现，不涉及协议和后端。
// ============================================================

#include <QJsonObject>
#include <QString>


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


#endif // HISTORY_EXPORTER_H
