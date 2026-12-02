
#ifndef JSONL_PARSER_H
#define JSONL_PARSER_H

#include <QByteArray>

#include <functional>


// 从缓冲区中提取所有完整的 JSONL 行，每提取一行调用一次 onLine
void processJsonlBuffer(
    QByteArray &buffer,
    const std::function<void(const QByteArray &line)> &onLine
);

#endif // JSONL_PARSER_H
