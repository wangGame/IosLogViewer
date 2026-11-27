"""Export iOS unified logs and split a logarchive into readable files on Windows."""
import argparse
from collections import Counter
from contextlib import ExitStack
from datetime import datetime, timedelta, timezone
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import time
import math

BASE = Path(__file__).resolve().parent
PARSER = BASE / "tools/unifiedlogs/unifiedlog_iterator-v0.7.0-x86_64-pc-windows-msvc/unifiedlog_iterator.exe"
TZ = timezone(timedelta(hours=8))


def report(progress, message):
    if progress:
        progress(message)


class TaskCancelled(RuntimeError):
    pass


def check_cancel(cancel):
    if cancel is not None and cancel.is_set():
        raise TaskCancelled("已停止处理，未完成的输出不能当作完整结果。")


def stop_process(process):
    if process.poll() is not None:
        return
    if os.name == "nt":
        subprocess.run(["taskkill", "/PID", str(process.pid), "/T", "/F"],
                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                       creationflags=subprocess.CREATE_NO_WINDOW)
    if process.poll() is None:
        process.kill()
    process.wait()


def run_command(command, stderr_file=None, cancel=None, timeout=None):
    check_cancel(cancel)
    with open(stderr_file, "w", encoding="utf-8") if stderr_file else ExitStack() as errors:
        process = subprocess.Popen(command, stdout=subprocess.PIPE,
                                stderr=errors if stderr_file else subprocess.PIPE,
                                text=True, encoding="utf-8", errors="replace",
                                env=dict(os.environ, PYTHONIOENCODING="utf-8", NO_COLOR="1"),
                                creationflags=subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0)
        started = time.monotonic()
        try:
            while True:
                check_cancel(cancel)
                if timeout is not None and time.monotonic() - started > timeout:
                    raise TimeoutError("设备请求超时")
                try:
                    stdout, stderr = process.communicate(timeout=0.2)
                    break
                except subprocess.TimeoutExpired:
                    continue
        except BaseException:
            stop_process(process)
            raise
    if process.returncode:
        error = Path(stderr_file).read_text(encoding="utf-8")[-4000:] if stderr_file else stderr
        raise RuntimeError(f"命令失败（{process.returncode}）：{error}")
    return stdout


def validate_hours(value):
    try:
        hours = float(value)
    except (ValueError, TypeError):
        raise ValueError("时长请输入大于 0 的小时数，例如 1、6、24 或 0.5。")
    if not math.isfinite(hours) or hours <= 0:
        raise ValueError("时长必须是大于 0 的有限数字，单位为小时。")
    return hours


def export_24h(udid, output, apps=(), progress=None, cancel=None, hours=24):
    check_cancel(cancel)
    hours = validate_hours(hours)
    output = Path(output).resolve()
    output.mkdir(parents=True, exist_ok=True)
    end = datetime.now(timezone.utc)
    start = end - timedelta(hours=hours)
    archive = output / "device.logarchive"
    if archive.exists():
        raise ValueError("输出目录已包含 device.logarchive，请选择新的输出目录，避免覆盖。")
    metadata = {"udid": udid, "start": start.isoformat(), "end": end.isoformat(),
                "status": "exporting", "archive": str(archive), "hours": hours}
    manifest = output / "export.json"
    manifest.write_text(json.dumps(metadata, ensure_ascii=False, indent=2), encoding="utf-8")
    try:
        report(progress, f"正在导出设备最近 {hours:g} 小时日志，可能需要几分钟……")
        run_command([str(BASE / ".venv/Scripts/python.exe"), "-m", "pymobiledevice3", "syslog", "collect",
                     str(archive), "--udid", udid, "--start-time", str(int(start.timestamp()))],
                    output / "export-diagnostics.txt", cancel=cancel)
        summary = parse_archive(archive, output / "parsed", apps, start, end, progress, cancel=cancel, hours=hours)
        metadata.update(status="complete", summary=summary)
        return output / "parsed"
    except Exception as error:
        metadata.update(status="cancelled" if isinstance(error, TaskCancelled) else "failed", error=str(error))
        raise
    finally:
        manifest.write_text(json.dumps(metadata, ensure_ascii=False, indent=2), encoding="utf-8")


def safe_name(name):
    name = re.sub(r'[<>:"/\\|?*\x00-\x1f]', "_", name).strip(" .") or "unknown"
    # Stable suffix prevents two process names becoming the same Windows folder.
    if len(name) > 100:
        name = name[:90] + "-" + hashlib.sha256(name.encode()).hexdigest()[:8]
    if name.upper() in {"CON", "PRN", "AUX", "NUL", *[f"COM{i}" for i in range(1, 10)], *[f"LPT{i}" for i in range(1, 10)]}:
        name = "_" + name
    return name


def app_identity(spec):
    if isinstance(spec, dict):
        return str(spec["name"]), str(spec["executable"]), str(spec.get("path", "")), str(spec.get("bundle_id", ""))
    display, separator, process = spec.partition("=")
    return display, process if separator else display, "", ""


def parse_time(value):
    # Apple crash headers insert a space before +0800; fromisoformat rejects that form.
    value = re.sub(r"\s+([+-]\d{4})$", r"\1", str(value))
    parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    return parsed.replace(tzinfo=TZ) if parsed.tzinfo is None else parsed


def normalize(entry):
    stamp = parse_time(entry.get("timestamp", ""))
    path = str(entry.get("process") or "")
    name = path.replace("\\", "/").rsplit("/", 1)[-1] or "unknown"
    level = str(entry.get("log_type") or "UNKNOWN").upper()
    return {"timestamp": stamp.astimezone(TZ).isoformat(timespec="microseconds"),
            "process": name, "process_path": path, "pid": entry.get("pid"), "level": level,
            "subsystem": entry.get("subsystem", ""), "category": entry.get("category", ""),
            "message": entry.get("message", ""), "evidence": entry.get("evidence", "")}, stamp


def classify(path):
    if path.startswith(("/System/", "/usr/", "/sbin/", "/bin/")) or path in ("kernel", "/kernel"):
        return "system"
    if ".app/" in path or path.startswith("/Applications/"):
        return "app"
    return "unknown"


def parse_archive(archive, output, apps=(), start=None, end=None, progress=None, raw_source=None, cancel=None, hours=24):
    check_cancel(cancel)
    hours = validate_hours(hours)
    if apps and not raw_source:
        from history_index import parse_selected
        return parse_selected(archive, output, apps, start, end, progress, cancel=cancel, hours=hours)
    archive, output = Path(archive).resolve(), Path(output).resolve()
    if output.exists() and any(output.iterdir()):
        raise ValueError("解析输出目录必须为空，避免覆盖已有日志。")
    output.mkdir(parents=True, exist_ok=True)
    end = end or datetime.now(timezone.utc)
    start = start or end - timedelta(hours=hours)
    raw = Path(raw_source) if raw_source else output / "parser-raw.jsonl"
    if not raw_source:
        if not archive.is_dir() or not any(archive.rglob("*.tracev3")):
            raise ValueError("请选择包含 tracev3 文件的 .logarchive 文件夹。")
        if not PARSER.exists():
            raise RuntimeError("缺少 Windows 解析器，请运行 setup_history_parser.ps1。")
        report(progress, "正在解析二进制归档为 JSONL……")
        run_command([str(PARSER), "--mode", "log-archive", "--input", str(archive),
                     "--output", str(raw), "--format", "jsonl"], output / "parser-diagnostics.txt", cancel=cancel)
    aliases = {}
    for spec in apps:
        display, separator, process = spec.partition("=")
        aliases[(process if separator else display).strip().casefold()] = display.strip()
    counts, levels, app_counts = Counter(), Counter(), Counter()
    earliest = latest = None
    report(progress, f"正在筛选 {hours:g} 小时时间范围并拆分日志……")
    with ExitStack() as stack:
        handles = {}
        names = {}
        def write(relative, text):
            if relative not in handles:
                target = output / relative
                target.parent.mkdir(parents=True, exist_ok=True)
                handles[relative] = stack.enter_context(target.open("w", encoding="utf-8"))
            handles[relative].write(text)
        def app_folder(name):
            folder = "appname-" + safe_name(name)
            owner = names.get(folder.casefold())
            if owner is not None and owner != name:
                folder += "-" + hashlib.sha256(name.encode()).hexdigest()[:8]
            names[folder.casefold()] = name
            return folder
        # Always create the expected files, even if no matching messages exist.
        for relative in ("all.log", "all.jsonl", "system.log", "unknown.log"):
            write(relative, "")
        for display in aliases.values():
            folder = app_folder(display)
            for level in ("all", "error", "fault", "info", "debug", "default"):
                write(f"{folder}/app-{level}.log", "")
        with raw.open(encoding="utf-8") as source:
            for line in source:
                check_cancel(cancel)
                counts["parsed_lines"] += 1
                try:
                    entry, stamp = normalize(json.loads(line))
                except (ValueError, TypeError, AttributeError):
                    counts["invalid_or_missing_time"] += 1
                    continue
                if not start <= stamp <= end:
                    counts["outside_window"] += 1
                    continue
                earliest = stamp if earliest is None else min(earliest, stamp)
                latest = stamp if latest is None else max(latest, stamp)
                counts["included"] += 1
                levels[entry["level"]] += 1
                label = " / ".join(str(entry[k]) for k in ("subsystem", "category") if entry[k])
                text = f'{entry["timestamp"]} {entry["process"]}[{entry["pid"]}] <{entry["level"]}> {label}\n{entry["message"]}\n\n'
                write("all.log", text)
                write("all.jsonl", json.dumps(entry, ensure_ascii=False) + "\n")
                process_key = entry["process"].casefold()
                kind = "app" if process_key in aliases else classify(entry["process_path"])
                counts[kind] += 1
                if kind == "app":
                    name = aliases.get(process_key, entry["process"])
                    folder = app_folder(name)
                    app_counts[name] += 1
                    for level in ("all", "error", "fault", "info", "debug", "default"):
                        write(f"{folder}/app-{level}.log", "")
                    write(f"{folder}/app-all.log", text)
                    level = safe_name(entry["level"].lower())
                    write(f"{folder}/app-{level}.log", text)
                    if entry["level"] == "FAULT":
                        write(f"{folder}/app-error.log", text)
                else:
                    write(f"{kind}.log", text)
    summary = {"archive": str(archive), "start": start.isoformat(), "end": end.isoformat(),
               "counts": dict(counts), "levels": dict(levels), "apps": dict(app_counts),
               "requested_apps": list(apps), "earliest": earliest.isoformat() if earliest else None,
               "latest": latest.isoformat() if latest else None,
               "note": "error 包含 ERROR 和 FAULT；仅按日志级别分类，不根据消息猜测。unknown 为无法确定进程路径的记录。"}
    (output / "summary.json").write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
    if not raw_source and counts["included"]:
        # This is our generated intermediate file; normalized all.jsonl retains the results.
        raw.unlink()
    if not counts["included"]:
        report(progress, "解析完成，但所选时间范围内没有可还原记录；请检查 summary.json 和 parser-diagnostics.txt。")
    else:
        report(progress, f'已完成：{counts["included"]} 条日志，输出至 {output}')
    return summary


def main():
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    sys.stderr.reconfigure(encoding="utf-8", errors="replace")
    parser = argparse.ArgumentParser(description="iOS 自定义小时数的历史日志导出与 Windows 解析")
    sub = parser.add_subparsers(dest="command", required=True)
    for name in ("export", "parse"):
        command = sub.add_parser(name)
        command.add_argument("--output", type=Path)
        command.add_argument("--app", action="append", default=[], help="进程名，或 显示名称=进程名，可重复")
        command.add_argument("--hours", type=validate_hours, default=24, help="最近几小时，支持小数，默认24")
        if name == "export":
            command.add_argument("--udid", required=True)
        else:
            command.add_argument("archive", type=Path)
            command.add_argument("--end", help="窗口结束时间，ISO格式；默认 export.json 的时间，否则当前时间")
    args = parser.parse_args()
    output = args.output or BASE / "exports" / datetime.now().strftime("history24h-%Y%m%d-%H%M%S-%f")
    if args.command == "export":
        export_24h(args.udid, output, args.app, lambda text: print(text, flush=True), hours=args.hours)
    else:
        metadata = args.archive.parent / "export.json"
        end = parse_time(args.end) if args.end else None
        if end is None and metadata.exists():
            end = parse_time(json.loads(metadata.read_text(encoding="utf-8"))["end"])
        parse_archive(args.archive, output, args.app, end=end, progress=lambda text: print(text, flush=True), hours=args.hours)


if __name__ == "__main__":
    try:
        main()
    except Exception as error:
        print(f"失败：{error}", file=sys.stderr)
        sys.exit(1)
