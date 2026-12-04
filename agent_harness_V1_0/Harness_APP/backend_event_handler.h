#ifndef BACKEND_EVENT_HANDLER_H
#define BACKEND_EVENT_HANDLER_H

#include <QByteArray>
#include <QHash>
#include <QJsonObject>
#include <QString>

class QTimer;
struct BackendUiRefs;

struct ToolRenderState {
    int blockPos = -1;
    QString name;
    QString command;
    QString status = "running"; // running/success/failed/timed_out/denied
    QString output;
    int exitCode = 0;
    qint64 durationMs = 0;
    bool finished = false;
};

struct BackendState {
    bool connected = false;
    int userId = 0;
    QString skKey;
    QString model;

    bool assistantActive = false;
    int assistantBlockPos = -1;
    QString assistantText;

    QTimer *renderTimer = nullptr;
    bool renderDirty = false;

    QString currentConversationId;
    QString currentConversationTitle;
    bool historyBusy = false;

    bool loggedIn = false;
    int accountId = 0;
    QString accountEmail;
    QString accountUsername;
    bool authBusy = false;
    bool accountBusy = false;

    QHash<QString, ToolRenderState> toolBlocks;
    QString activeToolCallId;
    QTimer *toolRenderTimer = nullptr;
    bool toolRenderDirty = false;
    QString toolRenderCallId;
};

void setBackendUiDisconnected(const BackendUiRefs &ui, BackendState &state);
void setBackendUiUnauthenticated(const BackendUiRefs &ui, BackendState &state);
void setHistoryControlsEnabled(const BackendUiRefs &ui, const BackendState &state);
void setAccountControlsEnabled(const BackendUiRefs &ui, const BackendState &state);
void openProfileDialog(const BackendUiRefs &ui, const BackendState &state);
void setAuthStatus(const BackendUiRefs &ui, const QString &text);
void setAuthControlsEnabled(const BackendUiRefs &ui, const BackendState &state);
void showAuthPage(const BackendUiRefs &ui);
void showChatPage(const BackendUiRefs &ui);
void appendChatNotice(const BackendUiRefs &ui, BackendState &state, const QString &text, const QString &color);
void appendChatUserMessage(const BackendUiRefs &ui, BackendState &state, const QString &text);
void handleBackendEvent(const QByteArray &line, const BackendUiRefs &ui, BackendState &state);

void beginToolCallBlock(const BackendUiRefs &ui, BackendState &state, const QString &callId, const QString &name, const QJsonObject &args);
void appendToolCallOutput(const BackendUiRefs &ui, BackendState &state, const QString &callId, const QString &chunk, bool isStderr);
void finishToolCallBlock(const BackendUiRefs &ui, BackendState &state, const QString &callId, const QJsonObject &result);

#endif // BACKEND_EVENT_HANDLER_H
