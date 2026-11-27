"""Reusable SQLite index: parse once, query only selected applications thereafter."""
import csv
from collections import Counter
from contextlib import ExitStack, closing
from datetime import datetime, timedelta, timezone
import hashlib
import json
from pathlib import Path
import sqlite3
import time
import zlib
from history_tool import BASE, PARSER, normalize, parse_time, report, run_command, safe_name, app_identity, check_cancel, TaskCancelled, validate_hours

VERSION = 1


def cache_path(archive):
    archive = Path(archive).resolve()
    files = sorted((str(p.relative_to(archive)), p.stat().st_size, p.stat().st_mtime_ns)
                   for p in archive.rglob("*") if p.is_file())
    key = hashlib.sha256(json.dumps([VERSION, str(archive), files]).encode()).hexdigest()[:24]
    folder = BASE / "cache/history"
    folder.mkdir(parents=True, exist_ok=True)
    return folder / (key + ".sqlite")


def csv_entry(row):
    return {"timestamp": row["Timestamp"], "process": row["Process"], "log_type": row["Log Type"],
            "pid": row["PID"], "subsystem": row["Subsystem"], "category": row["Category"], "message": row["Message"]}


def prepare_index(archive, progress=None, cancel=None):
    check_cancel(cancel)
    archive = Path(archive).resolve()
    if not archive.is_dir() or not any(archive.rglob("*.tracev3")):
        raise ValueError("请选择 .logarchive 文件夹。")
    target = cache_path(archive)
    if target.exists():
        with closing(sqlite3.connect(target)) as connection:
            if connection.execute("SELECT value FROM meta WHERE key='complete'").fetchone():
                report(progress, "使用已有索引，无需重新解析归档。")
                return target
    temporary = target.with_suffix(".building.sqlite")
    if temporary.exists():
        raise RuntimeError("该归档正在建立索引，或上次中断留下未完成索引；请稍后重试或删除 cache/history 中的 .building.sqlite 文件。")
    # Reuse earlier normalized results where available to avoid another binary parse.
    source = archive.parent / "parsed/all.jsonl"
    csv_path = target.with_suffix(".csv")
    diagnostic = target.with_suffix(".diagnostics.txt")
    try:
        # Reserve the build path before invoking the binary parser.
        temporary.touch(exist_ok=False)
        if not source.exists():
            if not PARSER.exists():
                raise RuntimeError("缺少 Windows 解析器。")
            report(progress, "首次扫描归档：使用精简 CSV，避免巨大的 JSON 参数中间文件……")
            run_command([str(PARSER), "--mode", "log-archive", "--input", str(archive),
                         "--output", str(csv_path), "--format", "csv"], diagnostic, cancel=cancel)
            source = csv_path
        else:
            report(progress, "复用之前的 all.jsonl，跳过二进制解析。")
        started = time.monotonic()
        counts, paths = Counter(), {}
        invalid = 0
        with closing(sqlite3.connect(temporary)) as connection:
            connection.set_progress_handler(lambda: int(cancel is not None and cancel.is_set()), 10000)
            connection.execute("PRAGMA journal_mode=OFF")
            connection.execute("PRAGMA synchronous=OFF")
            connection.execute("CREATE TABLE logs(process TEXT, timestamp REAL, payload BLOB)")
            connection.execute("CREATE TABLE meta(key TEXT PRIMARY KEY, value TEXT)")
            batch = []
            with source.open(encoding="utf-8-sig", newline="") as stream:
                if source.suffix == ".csv":
                    csv.field_size_limit(16 * 1024 * 1024)
                    entries = (csv_entry(row) for row in csv.DictReader(stream))
                else:
                    entries = (json.loads(line) for line in stream)
                for entry in entries:
                    check_cancel(cancel)
                    try:
                        if "process_path" in entry:
                            normalized, stamp = entry, parse_time(entry["timestamp"])
                        else:
                            normalized, stamp = normalize(entry)
                        process = normalized["process"]
                        paths[process] = normalized["process_path"]
                        counts[process] += 1
                        payload = zlib.compress(json.dumps(normalized, ensure_ascii=False, separators=(",", ":")).encode(), 1)
                        batch.append((process.casefold(), stamp.timestamp(), payload))
                    except (ValueError, KeyError, TypeError):
                        invalid += 1
                        continue
                    if len(batch) >= 5000:
                        connection.executemany("INSERT INTO logs VALUES(?,?,?)", batch)
                        batch.clear()
                        if sum(counts.values()) % 100000 == 0:
                            report(progress, f"已索引 {sum(counts.values()):,} 条；后续导出只查询勾选应用。")
                if batch:
                    connection.executemany("INSERT INTO logs VALUES(?,?,?)", batch)
            connection.execute("CREATE INDEX process_time ON logs(process,timestamp)")
            check_cancel(cancel)
            catalog = [{"name": name, "executable": name, "bundle_id": "", "path": paths[name], "count": count}
                       for name, count in counts.items() if ".app/" in paths[name] or paths[name].startswith("/Applications/")]
            for key, value in {"apps": catalog, "counts": dict(counts), "invalid": invalid,
                               "archive": str(archive), "seconds": round(time.monotonic()-started, 2), "complete": True}.items():
                connection.execute("INSERT INTO meta VALUES(?,?)", (key, json.dumps(value, ensure_ascii=False)))
            connection.commit()
        temporary.replace(target)
        report(progress, f"索引完成：{sum(counts.values()):,} 条，后续可直接选择应用导出。")
        return target
    except Exception:
        if temporary.exists():
            temporary.unlink()
        check_cancel(cancel)
        raise
    finally:
        if csv_path.exists():
            csv_path.unlink()


def list_index_apps(index):
    with closing(sqlite3.connect(index)) as connection:
        return json.loads(connection.execute("SELECT value FROM meta WHERE key='apps'").fetchone()[0])


def parse_selected(archive, output, apps, start=None, end=None, progress=None, cancel=None, hours=24):
    check_cancel(cancel)
    hours = validate_hours(hours)
    if not apps:
        raise ValueError("请至少勾选一个应用。")
    output = Path(output)
    if output.exists() and any(output.iterdir()):
        raise ValueError("请选择新的空输出目录。")
    output.mkdir(parents=True, exist_ok=True)
    index = prepare_index(archive, progress, cancel=cancel)
    end = end or datetime.now(timezone.utc)
    start = start or end - timedelta(hours=hours)
    summary = {"mode": "selected_apps", "archive": str(archive), "index": str(index),
               "start": start.isoformat(), "end": end.isoformat(), "hours": (end-start).total_seconds()/3600, "apps": {}, "levels": {}, "included": 0,
               "note": "只输出选中应用；app-error 包含 ERROR 和 FAULT，不代表每条都造成崩溃。"}
    with closing(sqlite3.connect(index)) as connection:
        for spec in apps:
            check_cancel(cancel)
            display, process, app_path, bundle_id = app_identity(spec)
            app_directory = next((part.casefold() for part in app_path.split("/") if part.endswith(".app")), "")
            folder = output / ("appname-" + safe_name(display))
            if folder.exists():
                folder = output / (folder.name + "-" + hashlib.sha256(json.dumps(spec).encode()).hexdigest()[:8])
            folder.mkdir(parents=True)
            counts = Counter()
            report(progress, f"按索引提取 {display}（进程 {process}）……")
            with ExitStack() as stack:
                handles = {}
                def write(level, text):
                    if level not in handles:
                        handles[level] = stack.enter_context((folder / ("app-" + safe_name(level) + ".log")).open("w", encoding="utf-8"))
                    handles[level].write(text)
                for level in ("all", "error", "fault", "info", "debug", "default"):
                    write(level, "")
                for (payload,) in connection.execute(
                        "SELECT payload FROM logs WHERE process=? AND timestamp>=? AND timestamp<=? ORDER BY timestamp",
                        (process.casefold(), start.timestamp(), end.timestamp())):
                    check_cancel(cancel)
                    row = json.loads(zlib.decompress(payload))
                    if app_directory and app_directory not in row["process_path"].casefold().split("/"):
                        continue
                    level = row["level"].lower()
                    label = " / ".join(str(row[k]) for k in ("subsystem", "category") if row.get(k))
                    text = f'{row["timestamp"]} {row["process"]}[{row["pid"]}] <{row["level"]}> {label}\n{row["message"]}\n\n'
                    write("all", text)
                    write(level, text)
                    if level == "fault":
                        write("error", text)
                    counts[row["level"]] += 1
            count = sum(counts.values())
            from application_exceptions import extract_exceptions
            events = extract_exceptions(folder / "app-all.log", folder, cancel=cancel)
            summary["apps"][display] = {"process": process, "bundle_id": bundle_id, "count": count, "levels": dict(counts),
                                        "application_exception_events": len(events)}
            summary["included"] += count
            report(progress, f"{display}：{count:,} 条。" + ("未找到日志：可能没有保存或已清理，不代表没有崩溃。" if not count else ""))
            report(progress, f"{display}：从所有级别日志提取了 {len(events)} 个应用异常事件，详见 app-exceptions-summary.txt。")
    (output / "summary.json").write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
    report(progress, f"已完成，只生成勾选应用日志：{output}")
    return summary
