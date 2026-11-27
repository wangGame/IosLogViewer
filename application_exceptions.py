"""Extract Java/runtime exception events from app logs regardless of OS log level."""
import argparse
from collections import deque
import json
from pathlib import Path
import re
from history_tool import parse_time, check_cancel

HEADER = re.compile(r"^(\d{4}-\d\d-\d\dT\S+)\s+(.+?)\[(.*?)\]\s+<([^>]+)>\s*(.*)$")
ROOT = re.compile(r"\b(?:[A-Za-z_$][\w$]*\.)+[\w$]*(?:Exception|Error)\b(?!\s*\()|\bCaused by\s*:|\bSuppressed\s*:")
FATAL = re.compile(r"FATAL EXCEPTION|(?:unhandled|uncaught) exception|Terminating app due to", re.I)
TAG = re.compile(r"\[[^\]\n]*crash[^\]\n]*\]", re.I)
FRAME = re.compile(r"(?:^|\n|\]\s*)\s*at\s+[\w.$<>]+\([^\n]*\)|(?:^|\n|\]\s*)\s*\.\.\. \d+ more", re.M)
MESSAGE_ERROR = re.compile(r"\[(?:error|fatal)\]|\b(?:ERROR|FATAL)\s*:", re.I)


def records(path):
    current = None
    with Path(path).open(encoding="utf-8-sig") as source:
        for line in source:
            match = HEADER.match(line.rstrip("\n"))
            if match:
                if current:
                    current["message"] = "".join(current.pop("lines")).rstrip()
                    yield current
                current = {"timestamp": match[1], "process": match[2], "pid": match[3], "level": match[4],
                           "header": line.rstrip(), "lines": []}
            elif current:
                current["lines"].append(line)
    if current:
        current["message"] = "".join(current.pop("lines")).rstrip()
        yield current


def is_exception(message):
    message = message.replace(r"\t", "\t")
    return bool(ROOT.search(message) or FATAL.search(message) or TAG.search(message) or FRAME.search(message))


def format_record(record):
    return record["header"] + "\n" + record["message"] + "\n\n"


def extract_exceptions(source, output=None, cancel=None):
    source = Path(source)
    output = Path(output) if output else source.parent
    output.mkdir(parents=True, exist_ok=True)
    previous = deque(maxlen=10)
    active = None
    summaries = []
    with (output / "app-exceptions.log").open("w", encoding="utf-8") as exceptions, \
         (output / "app-exception-context.log").open("w", encoding="utf-8") as context, \
         (output / "app-message-errors.log").open("w", encoding="utf-8") as message_errors:
        def finish():
            nonlocal active
            if active is None:
                return
            number = len(summaries) + 1
            text = "\n".join(row["message"] for row in active["signal"])
            roots = list(dict.fromkeys(line.strip() for line in text.splitlines() if ROOT.search(line)))
            fatal = bool(FATAL.search(text))
            heading = f'===== 应用异常事件 {number} | {active["first"]["timestamp"]} | PID {active["first"]["pid"]} =====\n'
            heading += "证据：日志明确记录未捕获异常/应用终止。\n" if fatal else "证据：应用日志记录异常或栈；单凭此条不能证明进程崩溃。\n"
            exceptions.write(heading + "\n")
            for row in active["signal"]:
                exceptions.write(format_record(row))
            context.write(heading + "\n--- 之前的日志 ---\n")
            for row in active["before"]:
                context.write(format_record(row))
            context.write("--- 事件及之后的日志 ---\n")
            for row in active["context"]:
                context.write(format_record(row))
            summaries.append({"event": number, "timestamp": active["first"]["timestamp"],
                              "pid": active["first"]["pid"], "process": active["first"]["process"],
                              "termination_logged": fatal, "exception_lines": roots,
                              "record_count": len(active["signal"]), "source": str(source),
                              "note": "日志异常与 iOS 系统崩溃报告是两个独立来源；私密或截断内容无法还原。"})
            active = None

        for row in records(source):
            check_cancel(cancel)
            signal = is_exception(row["message"])
            if MESSAGE_ERROR.search(row["message"]):
                message_errors.write(format_record(row))
            if active:
                same_process = (row["process"], row["pid"]) == (active["first"]["process"], active["first"]["pid"])
                gap = (parse_time(row["timestamp"]) - parse_time(active["last_signal"]["timestamp"])).total_seconds()
                if not same_process or (signal and gap > 2) or (not signal and len(active["after"]) >= 10):
                    finish()
            if signal:
                if active is None:
                    active = {"first": row, "last_signal": row, "before": list(previous),
                              "signal": [], "context": [], "after": []}
                active["signal"].append(row)
                active["context"].append(row)
                active["last_signal"] = row
                active["after"].clear()
            elif active:
                active["context"].append(row)
                active["after"].append(row)
            previous.append(row)
        finish()
    (output / "app-exceptions-summary.json").write_text(json.dumps(summaries, ensure_ascii=False, indent=2), encoding="utf-8")
    with (output / "app-exceptions-summary.txt").open("w", encoding="utf-8") as summary:
        summary.write("应用日志异常摘要（独立于系统 .ips 报告）\n\n")
        for event in summaries:
            summary.write(f'事件 {event["event"]} | {event["timestamp"]} | PID {event["pid"]}\n')
            summary.write("日志记录应用终止/未捕获异常\n" if event["termination_logged"] else "发现异常线索，未单独证明应用终止\n")
            for line in event["exception_lines"]:
                summary.write(line + "\n")
            summary.write("完整栈：app-exceptions.log；前后文：app-exception-context.log\n\n")
        if not summaries:
            summary.write("未识别到应用异常记录；不代表应用没有崩溃。\n")
    return summaries


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="从已导出的应用日志提取 Java/运行时异常")
    parser.add_argument("--input", type=Path, required=True)
    parser.add_argument("--output", type=Path)
    args = parser.parse_args()
    result = extract_exceptions(args.input, args.output)
    print(f"Extracted {len(result)} exception events")
