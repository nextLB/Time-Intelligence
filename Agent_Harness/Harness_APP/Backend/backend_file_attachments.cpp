#include "backend_file_attachments.h"

#include "client_config.h"

#include <QFileInfo>
#include <QFontMetrics>
#include <QHBoxLayout>
#include <QLabel>
#include <QPushButton>
#include <QStringList>
#include <QVBoxLayout>
#include <QWidget>

#include <utility>

namespace {

// 单次最多可选择的文件数量（PDF/TXT/CSV/DOCX/PPTX/XLSX/XLS），
// 统一在 client_config.h 中配置。
constexpr int kMaxFiles = ClientConfig::kMaxFiles;

const QStringList &allowedSuffixes()
{
    static const QStringList suffixes = {
        QStringLiteral("pdf"),
        QStringLiteral("txt"),
        QStringLiteral("csv"),
        QStringLiteral("docx"),
        QStringLiteral("pptx"),
        QStringLiteral("xlsx"),
        QStringLiteral("xls"),
    };

    return suffixes;
}

QString mimeForSuffix(const QString &suffix)
{
    const QString lower = suffix.toLower();

    if (lower == QStringLiteral("pdf")) {
        return QStringLiteral("application/pdf");
    }

    if (lower == QStringLiteral("txt")) {
        return QStringLiteral("text/plain");
    }

    if (lower == QStringLiteral("csv")) {
        return QStringLiteral("text/csv");
    }

    if (lower == QStringLiteral("docx")) {
        return QStringLiteral(
            "application/vnd.openxmlformats-officedocument"
            ".wordprocessingml.document"
        );
    }

    if (lower == QStringLiteral("pptx")) {
        return QStringLiteral(
            "application/vnd.openxmlformats-officedocument"
            ".presentationml.presentation"
        );
    }

    if (lower == QStringLiteral("xlsx")) {
        return QStringLiteral(
            "application/vnd.openxmlformats-officedocument"
            ".spreadsheetml.sheet"
        );
    }

    if (lower == QStringLiteral("xls")) {
        return QStringLiteral("application/vnd.ms-excel");
    }

    return QStringLiteral("application/octet-stream");
}

} // namespace


BackendFileAttachments::BackendFileAttachments(
    QObject *parent,
    NoticeCallback notice
)
    : QObject(parent),
      m_notice(std::move(notice))
{
}


void BackendFileAttachments::setContainer(QWidget *attachmentBar)
{
    m_attachmentBar = attachmentBar;
    render();
}


void BackendFileAttachments::setScrollContainer(QWidget *scroll)
{
    m_scrollContainer = scroll;
    render();
}


void BackendFileAttachments::addFile(const QString &path)
{
    if (m_locked) {
        return;
    }

    if (m_files.size() >= kMaxFiles) {
        notify(
            QString("最多上传 %1 个文件，请先移除已选文件")
                .arg(kMaxFiles)
        );
        return;
    }

    const QFileInfo info(path);

    if (!info.exists() || !info.isFile()) {
        notify("文件不存在或不是普通文件：" + info.fileName());
        return;
    }

    const QString suffix = info.suffix().toLower();

    if (!allowedSuffixes().contains(suffix)) {
        notify("暂只支持 PDF / TXT / CSV / DOCX / PPTX / XLSX / XLS 文件");
        return;
    }

    if (info.size() <= 0) {
        notify("文件为空，无法上传");
        return;
    }

    PendingFile file;

    file.path = info.absoluteFilePath();
    file.name = info.fileName();
    file.mime = mimeForSuffix(suffix);
    file.size = info.size();

    m_files.append(file);
    render();
}


void BackendFileAttachments::clear()
{
    m_files.clear();
    render();
}


bool BackendFileAttachments::isEmpty() const
{
    return m_files.isEmpty();
}


int BackendFileAttachments::count() const
{
    return m_files.size();
}


PendingFile BackendFileAttachments::first() const
{
    if (m_files.isEmpty()) {
        return PendingFile();
    }

    return m_files.first();
}


QList<PendingFile> BackendFileAttachments::allFiles() const
{
    return m_files;
}


void BackendFileAttachments::setLocked(bool locked)
{
    if (m_locked == locked) {
        return;
    }

    m_locked = locked;
    render();
}


QString BackendFileAttachments::formatSize(qint64 bytes)
{
    if (bytes < 1024) {
        return QStringLiteral("%1 B").arg(bytes);
    }

    if (bytes < 1024LL * 1024) {
        return QStringLiteral("%1 KB")
            .arg(bytes / 1024.0, 0, 'f', 1);
    }

    if (bytes < 1024LL * 1024 * 1024) {
        return QStringLiteral("%1 MB")
            .arg(bytes / (1024.0 * 1024.0), 0, 'f', 1);
    }

    return QStringLiteral("%1 GB")
        .arg(bytes / (1024.0 * 1024.0 * 1024.0), 0, 'f', 2);
}


void BackendFileAttachments::render()
{
    if (!m_attachmentBar) {
        return;
    }

    auto *layout = qobject_cast<QHBoxLayout *>(
        m_attachmentBar->layout()
    );

    if (!layout) {
        return;
    }

    while (QLayoutItem *child = layout->takeAt(0)) {
        if (QWidget *widget = child->widget()) {
            widget->deleteLater();
        }

        delete child;
    }

    if (m_files.isEmpty()) {
        m_attachmentBar->hide();

        if (m_scrollContainer) {
            m_scrollContainer->hide();
        }

        return;
    }

    for (int i = 0; i < m_files.size(); ++i) {
        const PendingFile &file = m_files.at(i);

        auto *chip = new QWidget(m_attachmentBar);

        chip->setObjectName("fileChip");
        chip->setAttribute(Qt::WA_StyledBackground, true);

        auto *chipLayout = new QHBoxLayout(chip);

        chipLayout->setContentsMargins(8, 4, 8, 4);
        chipLayout->setSpacing(8);

        auto *icon = new QLabel(
            QFileInfo(file.name).suffix().toUpper(),
            chip
        );

        icon->setObjectName("fileChipIcon");
        icon->setAlignment(Qt::AlignCenter);
        icon->setFixedSize(34, 34);

        auto *textWrap = new QWidget(chip);

        auto *textLayout = new QVBoxLayout(textWrap);

        textLayout->setContentsMargins(0, 0, 0, 0);
        textLayout->setSpacing(1);

        auto *name = new QLabel(textWrap);

        name->setObjectName("fileChipName");
        name->setToolTip(file.path);
        name->setText(
            name->fontMetrics().elidedText(
                file.name,
                Qt::ElideMiddle,
                260
            )
        );

        auto *size = new QLabel(
            BackendFileAttachments::formatSize(file.size),
            textWrap
        );

        size->setObjectName("fileChipSize");

        textLayout->addWidget(name);
        textLayout->addWidget(size);

        auto *remove = new QPushButton("×", chip);

        remove->setObjectName("fileChipRemove");
        remove->setFixedSize(22, 22);
        remove->setCursor(Qt::PointingHandCursor);
        remove->setEnabled(!m_locked);

        QObject::connect(
            remove,
            &QPushButton::clicked,
            this,
            [this, i]() {
                if (m_locked) {
                    return;
                }

                if (i >= 0 && i < m_files.size()) {
                    m_files.removeAt(i);
                    render();
                }
            }
        );

        chipLayout->addWidget(icon);
        chipLayout->addWidget(textWrap, 1);
        chipLayout->addWidget(remove);

        layout->addWidget(chip);
    }

    layout->addStretch(1);
    m_attachmentBar->show();

    if (m_scrollContainer) {
        m_scrollContainer->show();
    }
}


void BackendFileAttachments::notify(const QString &message)
{
    if (m_notice) {
        m_notice(message);
    }
}
