#ifndef BACKEND_MAILBOX_H
#define BACKEND_MAILBOX_H

// ============================================================
// backend_mailbox.h
//
// App 内“钉钉信箱”窗口：展示引擎持久化的审批提醒邮件，
// 支持查看表单详情、标记已读、全部已读和删除。
// 与 Agent 的通信仍走现有 TCP JSONL，由 BackendController 转发。
// ============================================================

#include <QDialog>
#include <QHash>
#include <QJsonObject>
#include <QString>

#include <functional>

class QLabel;
class QListWidget;
class QListWidgetItem;
class QPushButton;
class QTextBrowser;


class MailboxDialog final : public QDialog
{
public:
    explicit MailboxDialog(
        QWidget *parent,
        std::function<void(const QJsonObject &)> sender
    );

    // 处理引擎返回的 mailbox_* 事件。
    void handleServerEvent(const QJsonObject &event);

    // 重新拉取信箱列表（用于打开窗口/收到新通知时）。
    void requestRefresh();

    // 清空界面数据（退出登录/切换账号/断开连接时）。
    void reset();

private:
    void requestList();
    void requestDetail(const QString &eventId);
    void markRead(const QString &eventId);
    void markAllRead();
    void deleteSelected();
    void setStatusText(const QString &text);

    void applyList(const QJsonObject &event);
    void applyDetail(const QJsonObject &event);
    void applyUpdated(const QJsonObject &event);
    void applyError(const QJsonObject &event);

    void refreshItemDisplay(const QString &eventId);
    QListWidgetItem *findItemByEventId(const QString &eventId) const;
    static QString itemDisplayText(const QJsonObject &item);
    static QString renderDetailHtml(
        const QJsonObject &item,
        const QJsonObject &detail,
        const QString &detailError,
        bool detailPending
    );

    std::function<void(const QJsonObject &)> m_send;

    QLabel *m_statusLabel = nullptr;
    QListWidget *m_messageList = nullptr;
    QTextBrowser *m_detailView = nullptr;
    QPushButton *m_markAllButton = nullptr;
    QPushButton *m_deleteButton = nullptr;

    QString m_selectedEventId;
    QHash<QString, QJsonObject> m_items;
};


#endif // BACKEND_MAILBOX_H
