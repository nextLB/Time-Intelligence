#ifndef LOCAL_TOOLS_H
#define LOCAL_TOOLS_H

#include <QByteArray>
#include <QElapsedTimer>
#include <QHash>
#include <QJsonObject>
#include <QObject>
#include <QProcess>
#include <QString>

class LocalToolExecutor : public QObject
{
    Q_OBJECT

public:
    explicit LocalToolExecutor(QObject *parent = nullptr);

    void execute(
        const QString &callId,
        const QString &name,
        const QJsonObject &args
    );

signals:
    void output(const QString &callId, const QString &chunk, bool isStderr);
    void finished(const QString &callId, const QJsonObject &result);

private:
    struct RunningProcess {
        QProcess *process = nullptr;
        QElapsedTimer timer;
        QString cwd;
        int timeoutMs = 120000;
        QByteArray stdoutRaw;
        QByteArray stderrRaw;
        QString stdoutText;
        QString stderrText;
    };

    void runWindowsCommand(const QString &callId, const QJsonObject &args);
    void emitOutput(const QString &callId, bool isStderr);
    QString decodeProcessOutput(const QByteArray &bytes) const;

    QJsonObject makeResult(
        bool ok,
        int exitCode,
        bool timedOut,
        qint64 durationMs,
        const QString &cwd,
        const QString &stdoutText,
        const QString &stderrText
    ) const;

private:
    QHash<QString, RunningProcess> m_running;
};

#endif // LOCAL_TOOLS_H
