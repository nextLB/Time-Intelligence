#include "conversation_list.h"

#include <QAction>
#include <QFont>
#include <QMenu>
#include <QMouseEvent>
#include <QPainter>
#include <QPalette>
#include <QStyle>
#include <QStyledItemDelegate>
#include <QStyleOptionViewItem>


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
