
#include "jsonl_parser.h"


// ============================================================
// 解析后端返回的 JSONL 数据
// ============================================================

void processJsonlBuffer(
    QByteArray &buffer,
    const std::function<void(const QByteArray &line)> &onLine
)
{
    while (true) {

        const qsizetype newlineIndex =
            buffer.indexOf('\n');

        // 当前缓冲区还没有完整的一行
        if (newlineIndex < 0) {
            break;
        }

        // 取出完整的一行并从缓冲区移除
        const QByteArray line =
            buffer.left(newlineIndex).trimmed();

        buffer.remove(0, newlineIndex + 1);

        if (line.isEmpty()) {
            continue;
        }

        onLine(line);
    }
}
