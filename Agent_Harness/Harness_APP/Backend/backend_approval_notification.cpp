#include "backend_approval_notification.h"

#include "client_config.h"
#include "ui_theme.h"

#include <QFrame>
#include <QGuiApplication>
#include <QHBoxLayout>
#include <QHash>
#include <QLabel>
#include <QList>
#include <QPointer>
#include <QPushButton>
#include <QRect>
#include <QScreen>
#include <QTimer>
#include <QVBoxLayout>
#include <QWidget>


namespace {

constexpr int kBubbleWidth =
    ClientConfig::kApprovalBubbleWidth;
constexpr int kBubbleTimeoutMs =
    ClientConfig::kApprovalBubbleTimeoutMs;
constexpr int kBubbleMargin =
    ClientConfig::kApprovalBubbleMargin;
constexpr int kBubbleGap =
    ClientConfig::kApprovalBubbleGap;


} // namespace


class ApprovalNotificationBubble final : public QWidget
{
public:
    ApprovalNotificationBubble(
        QWidget *anchor,
        const QString &text,
        bool summary
    );

    QWidget *anchorWidget() const
    {
        return m_anchorWidget;
    }

private:
    QPointer<QWidget> m_anchorWidget;
};


ApprovalNotificationBubble::ApprovalNotificationBubble(
    QWidget *anchor,
    const QString &text,
    bool summary
)
    : QWidget(
          anchor ? anchor->window() : nullptr,
          Qt::Tool
              | Qt::FramelessWindowHint
              | Qt::WindowStaysOnTopHint
      )
    , m_anchorWidget(anchor)
{
    setObjectName("approvalNotificationBubble");
    setWindowTitle("钉钉审批提醒");
    setWindowModality(Qt::NonModal);
    setAttribute(Qt::WA_ShowWithoutActivating, true);
    setAttribute(Qt::WA_TranslucentBackground, true);
    setAttribute(Qt::WA_DeleteOnClose, true);

    const ThemeColors colors = themeColors(currentTheme());

    auto *outerLayout = new QVBoxLayout(this);
    outerLayout->setContentsMargins(0, 0, 0, 0);

    auto *card = new QFrame(this);
    card->setObjectName("approvalBubbleCard");
    card->setAttribute(Qt::WA_StyledBackground, true);
    outerLayout->addWidget(card);

    card->setStyleSheet(QString(
        "QFrame#approvalBubbleCard {"
        "  background-color: %1;"
        "  border: 1px solid %2;"
        "  border-radius: 10px;"
        "}"
        "QLabel#approvalBubbleHeader {"
        "  color: %3;"
        "  font-size: 12px;"
        "  font-weight: 600;"
        "  background: transparent;"
        "}"
        "QLabel#approvalBubbleText {"
        "  color: %4;"
        "  font-size: 14px;"
        "  background: transparent;"
        "}"
        "QPushButton#approvalBubbleClose {"
        "  color: %5;"
        "  border: none;"
        "  background: transparent;"
        "  font-size: 18px;"
        "  padding: 0px;"
        "}"
        "QPushButton#approvalBubbleClose:hover {"
        "  color: %4;"
        "  background-color: %6;"
        "  border-radius: 11px;"
        "}"
    )
        .arg(colors.surfaceAlt)
        .arg(colors.border)
        .arg(colors.accent)
        .arg(colors.text)
        .arg(colors.textMuted)
        .arg(colors.surfaceBg)
    );

    auto *cardLayout = new QVBoxLayout(card);
    cardLayout->setContentsMargins(16, 10, 10, 12);
    cardLayout->setSpacing(6);

    auto *headerRow = new QHBoxLayout();
    headerRow->setContentsMargins(0, 0, 0, 0);
    headerRow->setSpacing(8);

    auto *header = new QLabel(
        summary ? "钉钉审批 · 未读提醒" : "钉钉审批提醒",
        card
    );
    header->setObjectName("approvalBubbleHeader");
    headerRow->addWidget(header, 1);

    auto *closeButton = new QPushButton("×", card);
    closeButton->setObjectName("approvalBubbleClose");
    closeButton->setFlat(true);
    closeButton->setFixedSize(22, 22);
    closeButton->setCursor(Qt::PointingHandCursor);
    closeButton->setToolTip("关闭通知");
    closeButton->setFocusPolicy(Qt::NoFocus);
    connect(
        closeButton,
        &QPushButton::clicked,
        this,
        &QWidget::close
    );
    headerRow->addWidget(
        closeButton,
        0,
        Qt::AlignRight | Qt::AlignVCenter
    );
    cardLayout->addLayout(headerRow);

    auto *body = new QLabel(text, card);
    body->setObjectName("approvalBubbleText");
    body->setTextFormat(Qt::PlainText);
    body->setWordWrap(true);
    body->setTextInteractionFlags(Qt::NoTextInteraction);
    cardLayout->addWidget(body);

    setFixedWidth(kBubbleWidth);
    ensurePolished();
    adjustSize();

    auto *timer = new QTimer(this);
    timer->setSingleShot(true);
    connect(timer, &QTimer::timeout, this, &QWidget::close);
    timer->start(kBubbleTimeoutMs);
}


namespace {

QList<QPointer<ApprovalNotificationBubble>> &bubbleList()
{
    static QList<QPointer<ApprovalNotificationBubble>> bubbles;
    return bubbles;
}


void repositionBubbles()
{
    QHash<QWidget *, int> offsets;

    for (const QPointer<ApprovalNotificationBubble> &pointer : bubbleList()) {
        ApprovalNotificationBubble *bubble = pointer.data();

        if (bubble == nullptr) {
            continue;
        }

        QWidget *anchor = bubble->anchorWidget();

        if (anchor == nullptr) {
            continue;
        }

        QWidget *window = anchor->window();

        if (window == nullptr || !window->isVisible()) {
            continue;
        }

        // 手机布局切换到历史区时 chatView 可能隐藏，此时退回主窗口定位。
        const QRect anchorRect = anchor->isVisible()
            ? QRect(anchor->mapToGlobal(QPoint(0, 0)), anchor->size())
            : QRect(window->mapToGlobal(QPoint(0, 0)), window->size());
        QScreen *screen = nullptr;

        screen = QGuiApplication::screenAt(window->geometry().center());

        if (screen == nullptr) {
            screen = QGuiApplication::primaryScreen();
        }

        const QRect available = screen != nullptr
            ? screen->availableGeometry()
            : QRect(0, 0, 1920, 1080);

        int x = anchorRect.right() - bubble->width() - kBubbleMargin;
        int y = anchorRect.top() + kBubbleMargin
            + offsets.value(anchor, 0);

        const int minX = available.left() + kBubbleMargin;
        const int maxX = qMax(
            minX,
            available.right() - bubble->width() - kBubbleMargin
        );
        const int minY = available.top() + kBubbleMargin;
        const int maxY = qMax(
            minY,
            available.bottom() - bubble->height() - kBubbleMargin
        );

        x = qBound(minX, x, maxX);
        y = qBound(minY, y, maxY);

        bubble->move(x, y);
        offsets[anchor] = offsets.value(anchor, 0)
            + bubble->height() + kBubbleGap;
    }

    auto &bubbles = bubbleList();

    for (int index = bubbles.size() - 1; index >= 0; --index) {
        if (bubbles.at(index).isNull()) {
            bubbles.removeAt(index);
        }
    }
}


} // namespace


void showApprovalNotificationBubble(
    QWidget *anchor,
    const QString &text,
    bool summary
)
{
    if (anchor == nullptr) {
        return;
    }

    const QString message = text.trimmed();

    if (message.isEmpty()) {
        return;
    }

    auto *bubble = new ApprovalNotificationBubble(anchor, message, summary);
    bubbleList().append(bubble);
    bubble->show();
    repositionBubbles();
}
