#ifndef BACKEND_WORK_ORDER_H
#define BACKEND_WORK_ORDER_H

#include <QByteArray>
#include <QDialog>
#include <QJsonObject>
#include <QList>
#include <QMap>
#include <QPair>
#include <QString>

#include <functional>

class QComboBox;
class QLabel;
class QLineEdit;
class QListWidget;
class QPlainTextEdit;
class QPushButton;
class QTextBrowser;


// HarnessApp 内的工单窗口：创建、查看、下载附件、更新处理状态。
// 与 Agent 的通信仍走现有 TCP JSONL，由 BackendController 转发。
class WorkOrderDialog final : public QDialog
{
public:
    explicit WorkOrderDialog(
        QWidget *parent,
        std::function<void(const QJsonObject &)> sender
    );

    void handleServerEvent(const QJsonObject &event);

private:
    void refreshAll();
    void requestDetail(const QString &workOrderId);
    void handleAccounts(const QJsonObject &event);
    void handleOrders(const QJsonObject &event);
    void handleDetail(const QJsonObject &event);
    void handleCreated(const QJsonObject &event);
    void handleUpdated(const QJsonObject &event);
    void handleAttachment(const QJsonObject &event);
    void handleError(const QJsonObject &event);
    void onCreateClicked();
    void onUpdateClicked();
    void onAddFilesClicked();
    void setStatusText(const QString &text);

    std::function<void(const QJsonObject &)> m_send;

    QLabel *m_statusLabel = nullptr;
    QListWidget *m_orderList = nullptr;
    QLineEdit *m_titleEdit = nullptr;
    QPlainTextEdit *m_descriptionEdit = nullptr;
    QComboBox *m_assigneeCombo = nullptr;
    QComboBox *m_priorityCombo = nullptr;
    QListWidget *m_filesList = nullptr;
    QPushButton *m_createButton = nullptr;
    QTextBrowser *m_detailView = nullptr;
    QComboBox *m_statusCombo = nullptr;
    QLineEdit *m_noteEdit = nullptr;
    QPushButton *m_updateButton = nullptr;

    QString m_selectedOrderId;
    QMap<QString, QString> m_attachmentNames;
    QList<QPair<QString, QByteArray>> m_pendingFiles;
};

#endif // BACKEND_WORK_ORDER_H
