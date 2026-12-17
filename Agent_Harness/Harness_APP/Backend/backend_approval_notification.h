#ifndef BACKEND_APPROVAL_NOTIFICATION_H
#define BACKEND_APPROVAL_NOTIFICATION_H

#include <QString>

class QWidget;


// 显示一条非模态的钉钉审批通知气泡。
// anchor 是用于定位的聊天区域控件（同时决定气泡所属的主窗口）。
// summary 为 true 时显示未读汇总的标题。
void showApprovalNotificationBubble(
    QWidget *anchor,
    const QString &text,
    bool summary = false
);

#endif // BACKEND_APPROVAL_NOTIFICATION_H
