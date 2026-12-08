#include "local_tools.h"

#include <QDir>
#include <QFileInfo>
#include <QProcessEnvironment>
#include <QTimer>

namespace {
constexpr int kDefaultTimeoutMs = 120000;
constexpr int kMaxTimeoutMs = 300000;
constexpr int kMaxOutputChars = 12000;
}

LocalToolExecutor::LocalToolExecutor(QObject *parent)
    : QObject(parent)
{
}

void LocalToolExecutor::execute(
    const QString &callId,
    const QString &name,
    const QJsonObject &args
)
{
    if (name == "run_windows_command") {
        runWindowsCommand(callId, args);
        return;
    }

    emit finished(
        callId,
        makeResult(false, -1, false, 0, "", "",
                   QString("未知本地工具：%1").arg(name))
    );
}

QString LocalToolExecutor::decodeProcessOutput(const QByteArray &bytes) const
{
    QString text = QString::fromUtf8(bytes);

    if (text.contains(QChar::ReplacementCharacter)) {
        text = QString::fromLocal8Bit(bytes);
    }

    if (text.size() > kMaxOutputChars) {
        text = text.right(kMaxOutputChars);
        text.prepend("...[输出已截断，仅保留尾部]\n");
    }

    return text;
}

QJsonObject LocalToolExecutor::makeResult(
    bool ok,
    int exitCode,
    bool timedOut,
    qint64 durationMs,
    const QString &cwd,
    const QString &stdoutText,
    const QString &stderrText
) const
{
    QJsonObject result;

    result.insert("ok", ok);
    result.insert("exit_code", exitCode);
    result.insert("timed_out", timedOut);
    result.insert("duration_ms", static_cast<double>(durationMs));
    result.insert("cwd", cwd);
    result.insert("stdout", stdoutText);
    result.insert("stderr", stderrText);

    return result;
}

void LocalToolExecutor::emitOutput(const QString &callId, bool isStderr)
{
    auto it = m_running.find(callId);

    if (it == m_running.end()) {
        return;
    }

    RunningProcess &rec = it.value();
    QByteArray &raw = isStderr ? rec.stderrRaw : rec.stdoutRaw;
    QString &sent = isStderr ? rec.stderrText : rec.stdoutText;

    raw += isStderr
        ? rec.process->readAllStandardError()
        : rec.process->readAllStandardOutput();

    const QString decoded = decodeProcessOutput(raw);

    if (decoded.size() <= sent.size()) {
        return;
    }

    const QString chunk = decoded.mid(sent.size());

    sent = decoded;

    if (!chunk.isEmpty()) {
        emit output(callId, chunk, isStderr);
    }
}

void LocalToolExecutor::runWindowsCommand(
    const QString &callId,
    const QJsonObject &args
)
{
    if (m_running.contains(callId)) {
        emit finished(
            callId,
            makeResult(false, -1, false, 0, "", "", "重复的 call_id")
        );
        return;
    }

    const QString command = args.value("command").toString().trimmed();

    if (command.isEmpty()) {
        emit finished(
            callId,
            makeResult(false, -1, false, 0, "", "", "command 为空")
        );
        return;
    }

    int timeoutMs = args.value("timeout_ms").toInt(kDefaultTimeoutMs);

    if (timeoutMs <= 0) {
        timeoutMs = kDefaultTimeoutMs;
    }

    if (timeoutMs > kMaxTimeoutMs) {
        timeoutMs = kMaxTimeoutMs;
    }

    QString cwd = args.value("cwd").toString().trimmed();

    if (cwd.isEmpty()) {
        cwd = QDir::currentPath();
    }

    const QFileInfo cwdInfo(cwd);

    if (!cwdInfo.exists() || !cwdInfo.isDir()) {
        emit finished(
            callId,
            makeResult(false, -1, false, 0, cwd, "", "cwd 不存在或不是目录")
        );
        return;
    }

    auto *process = new QProcess(this);

    process->setProcessChannelMode(QProcess::SeparateChannels);
    process->setWorkingDirectory(cwd);

    QProcessEnvironment env = QProcessEnvironment::systemEnvironment();

    env.insert("PYTHONIOENCODING", "utf-8");
    process->setProcessEnvironment(env);

    RunningProcess rec;

    rec.process = process;
    rec.cwd = cwd;
    rec.timeoutMs = timeoutMs;
    rec.timer.start();
    m_running.insert(callId, rec);

    const QString wrapped =
        "[Console]::OutputEncoding=[System.Text.Encoding]::UTF8; "
        "$OutputEncoding=[System.Text.Encoding]::UTF8; "
        + command;

    connect(
        process,
        &QProcess::readyReadStandardOutput,
        this,
        [this, callId]() { emitOutput(callId, false); }
    );

    connect(
        process,
        &QProcess::readyReadStandardError,
        this,
        [this, callId]() { emitOutput(callId, true); }
    );

    connect(
        process,
        &QProcess::errorOccurred,
        this,
        [this, callId, process](QProcess::ProcessError) {
            if (!m_running.contains(callId)) {
                return;
            }

            if (process->state() == QProcess::NotRunning) {
                RunningProcess rec = m_running.take(callId);

                emit finished(
                    callId,
                    makeResult(
                        false,
                        -1,
                        false,
                        rec.timer.elapsed(),
                        rec.cwd,
                        rec.stdoutText,
                        rec.stderrText + "\n" + process->errorString()
                    )
                );

                process->deleteLater();
            }
        }
    );

    connect(
        process,
        &QProcess::finished,
        this,
        [this, callId, process](int exitCode, QProcess::ExitStatus) {
            if (!m_running.contains(callId)) {
                process->deleteLater();
                return;
            }

            emitOutput(callId, false);
            emitOutput(callId, true);

            RunningProcess rec = m_running.take(callId);
            const bool ok = (exitCode == 0);

            emit finished(
                callId,
                makeResult(
                    ok,
                    exitCode,
                    false,
                    rec.timer.elapsed(),
                    rec.cwd,
                    rec.stdoutText,
                    rec.stderrText
                )
            );

            process->deleteLater();
        }
    );

    QTimer::singleShot(timeoutMs, this, [this, callId, process]() {
        if (!m_running.contains(callId)) {
            return;
        }

        if (process->state() == QProcess::NotRunning) {
            return;
        }

        emitOutput(callId, false);
        emitOutput(callId, true);

        RunningProcess rec = m_running.take(callId);

        process->kill();
        process->waitForFinished(1000);
        rec.stdoutRaw += process->readAllStandardOutput();
        rec.stderrRaw += process->readAllStandardError();
        rec.stdoutText = decodeProcessOutput(rec.stdoutRaw);
        rec.stderrText = decodeProcessOutput(rec.stderrRaw);

        if (!rec.stderrText.isEmpty()) {
            rec.stderrText += "\n";
        }

        rec.stderrText += "[执行超时]";

        emit finished(
            callId,
            makeResult(
                false,
                -1,
                true,
                rec.timer.elapsed(),
                rec.cwd,
                rec.stdoutText,
                rec.stderrText
            )
        );

        process->deleteLater();
    });

    process->start(
        "powershell.exe",
        QStringList{
            "-NoLogo",
            "-NoProfile",
            "-NonInteractive",
            "-ExecutionPolicy", "Bypass",
            "-Command", wrapped
        }
    );
}
