#ifndef BACKEND_FILE_ATTACHMENTS_H
#define BACKEND_FILE_ATTACHMENTS_H

#include <QList>
#include <QObject>
#include <QString>
#include <QtGlobal>

#include <functional>

class QWidget;


// 一个待上传的本地文件（支持 PDF/TXT/CSV/DOCX/PPTX/XLSX/XLS，
// 数量上限见 client_config.h 的 ClientConfig::kMaxFiles）。
struct PendingFile
{
    QString path;      // 本地绝对路径
    QString name;      // 文件名（含扩展名）
    QString mime;      // 按扩展名推断的 MIME 类型
    qint64 size = 0;   // 字节数
};


class BackendFileAttachments : public QObject
{
    Q_OBJECT

public:
    using NoticeCallback = std::function<void(const QString &message)>;

    explicit BackendFileAttachments(
        QObject *parent = nullptr,
        NoticeCallback notice = nullptr
    );

    // 绑定文件附件栏容器；绑定后立即渲染一次。
    void setContainer(QWidget *attachmentBar);

    // 绑定外层滚动容器（可选）；附件栏显示/隐藏时同步控制它。
    void setScrollContainer(QWidget *scroll);

    // 添加本地文件；支持 PDF/TXT/CSV/DOCX/PPTX/XLSX/XLS，
    // 最多 ClientConfig::kMaxFiles 个。
    void addFile(const QString &path);

    // 清空全部文件并刷新界面。
    void clear();

    bool isEmpty() const;
    int count() const;

    // 当前待上传文件；没有时返回默认构造的 PendingFile。
    PendingFile first() const;

    // 当前全部待上传文件（按添加顺序）。
    QList<PendingFile> allFiles() const;

    // 上传期间锁定删除按钮，避免用户中途移除。
    void setLocked(bool locked);

    // 字节数 -> 可读大小。
    static QString formatSize(qint64 bytes);

private:
    void render();
    void notify(const QString &message);

    QWidget *m_attachmentBar = nullptr;
    QWidget *m_scrollContainer = nullptr;
    QList<PendingFile> m_files;
    NoticeCallback m_notice;
    bool m_locked = false;
};

#endif // BACKEND_FILE_ATTACHMENTS_H
