#ifndef CONVERSATION_LIST_H
#define CONVERSATION_LIST_H

// ============================================================
// conversation_list.h
//
// 历史会话列表控件。
//
// 在普通 QListWidget 的基础上：
//   1. 每条会话右侧绘制一个“...”入口；
//   2. 点击“...”弹出 删除 / 导出 菜单；
//   3. 通过信号把动作交给 BackendController 处理。
//
// 不改变现有 QListWidget 的 item 文本、选中和悬停样式。
// ============================================================

#include <QListWidget>
#include <QPoint>
#include <QString>

class QMouseEvent;


class ConversationListWidget : public QListWidget
{
    Q_OBJECT

public:
    explicit ConversationListWidget(QWidget *parent = nullptr);

signals:
    // 用户选择“删除对话”。
    void deleteRequested(const QString &conversationId);

    // 用户选择导出；format 为 "md" 或 "json"。
    void exportRequested(
        const QString &conversationId,
        const QString &format
    );

protected:
    // 点击每条右侧“...”时打开菜单，且不触发 itemClicked。
    void mousePressEvent(QMouseEvent *event) override;
    void mouseReleaseEvent(QMouseEvent *event) override;

private:
    bool isMoreArea(const QPoint &pos) const;

    void showMoreMenu(
        const QString &conversationId,
        const QPoint &globalPos
    );

    bool m_morePressed = false;
};


#endif // CONVERSATION_LIST_H
