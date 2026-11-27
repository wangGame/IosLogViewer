"""Attach saved app exception stacks to crash exports without binary archive parsing."""
from collections import deque, Counter
from contextlib import closing
from datetime import datetime, timedelta, timezone
import hashlib
import json
from pathlib import Path
import sqlite3
import zlib
from application_exceptions import HEADER, records, is_exception, extract_exceptions, format_record
from history_tool import BASE, app_identity, safe_name, parse_time


def collect_saved_exceptions(udid, output, apps, hours=24):
    output = Path(output)
    output.mkdir(parents=True, exist_ok=True)
    end = datetime.now(timezone.utc)
    start = end - timedelta(hours=hours)
    identities = [app_identity(spec) for spec in apps]
    wanted = {process.casefold() for _, process, _, _ in identities}
    collected = {display: {} for display, _, _, _ in identities}
    sources = []
    coverage = []

    def scan(rows, description, displays=None):
        before = deque(maxlen=10)
        after = 0
        occurrence = Counter()
        count = 0
        def keep(row):
            nonlocal count
            process = row["process"].casefold()
            if process not in wanted:
                return
            signature = hashlib.sha256((row["timestamp"] + row["process"] + row["pid"] + row["message"]).encode()).hexdigest()
            ordinal = occurrence[signature]
            occurrence[signature] += 1
            for display, executable, app_path, _ in identities:
                if executable.casefold() != process or (displays is not None and display not in displays):
                    continue
                app_directory = next((part.casefold() for part in app_path.split("/") if part.endswith(".app")), "")
                if app_directory and row.get("process_path") and app_directory not in row["process_path"].casefold().split("/"):
                    continue
                collected[display].setdefault((signature, ordinal), row)
            count += 1
        for row in rows:
            if row["process"].casefold() not in wanted or not start <= parse_time(row["timestamp"]) <= end:
                continue
            if is_exception(row["message"]):
                for previous in before:
                    keep(previous)
                before.clear()
                keep(row)
                after = 10
            elif after:
                keep(row)
                after -= 1
            else:
                before.append(row)
        if count:
            sources.append({"source": description, "candidate_records": count})

    # Small exception snapshots saved during live collection are the fastest source for new crashes.
    for snapshot in (BASE / "logs/live-exceptions").glob("*.json"):
        try:
            event = json.loads(snapshot.read_text(encoding="utf-8"))
            if event.get("udid") != udid or str(event.get("process", "")).casefold() not in wanted:
                continue
            def live_rows():
                for row in event.get("rows", []):
                    yield {"timestamp": row["time"], "process": row["process"], "pid": str(row["pid"]),
                           "process_path": row.get("process_path", ""), "level": row["level"], "message": row["message"],
                           "header": f'{row["time"]} {row["process"]}[{row["pid"]}] <{row["level"]}>'}
            scan(live_rows(), str(snapshot))
        except (OSError, ValueError, KeyError):
            continue

    # Prefer files already reduced to individual apps; do not read huge total/system logs.
    for manifest in sorted((BASE / "exports").glob("*/export.json"), key=lambda path: path.stat().st_mtime, reverse=True):
        try:
            info = json.loads(manifest.read_text(encoding="utf-8"))
            if info.get("udid") != udid:
                continue
            if info.get("start") and info.get("end"):
                coverage.append({"start": info["start"], "end": info["end"], "source": str(manifest)})
                if parse_time(info["end"]) < start or parse_time(info["start"]) > end:
                    continue
            for folder in (manifest.parent / "parsed").glob("appname-*"):
                source = folder / "app-all.log"
                if not source.exists():
                    source = folder / "app-default.log"
                if not source.exists() or not source.stat().st_size:
                    continue
                with source.open(encoding="utf-8-sig") as stream:
                    first = HEADER.match(stream.readline().rstrip())
                if not first or first[2].casefold() not in wanted:
                    continue
                displays = []
                for display, process, app_path, _ in identities:
                    directory = next((part[:-4] for part in app_path.split("/") if part.endswith(".app")), "")
                    if not directory or folder.name in ("appname-" + safe_name(display), "appname-" + safe_name(directory)):
                        displays.append(display)
                scan(records(source), str(source), displays)
        except (OSError, ValueError, KeyError):
            continue

    # Existing compressed indices are queried directly; never invoke prepare_index here.
    for index in (BASE / "cache/history").glob("*.sqlite"):
        if index.name.endswith(".building.sqlite"):
            continue
        try:
            with closing(sqlite3.connect(f"{index.resolve().as_uri()}?mode=ro", uri=True)) as connection:
                archive = json.loads(connection.execute("SELECT value FROM meta WHERE key='archive'").fetchone()[0])
                manifest = Path(archive).parent / "export.json"
                if not manifest.exists() or json.loads(manifest.read_text(encoding="utf-8")).get("udid") != udid:
                    continue
                for process in wanted:
                    def rows():
                        for (payload,) in connection.execute("SELECT payload FROM logs WHERE process=? AND timestamp>=? AND timestamp<=? ORDER BY timestamp",
                                                             (process, start.timestamp(), end.timestamp())):
                            row = json.loads(zlib.decompress(payload))
                            yield {"timestamp": row["timestamp"], "process": row["process"], "pid": str(row["pid"]),
                                   "process_path": row["process_path"],
                                   "level": row["level"], "message": row["message"],
                                   "header": f'{row["timestamp"]} {row["process"]}[{row["pid"]}] <{row["level"]}>'}
                    scan(rows(), str(index))
        except (OSError, ValueError, sqlite3.Error, TypeError):
            continue

    results = {}
    for display, process, _, _ in identities:
        folder = output / ("appname-" + safe_name(display))
        folder.mkdir(exist_ok=True)
        candidates = sorted(collected[display].values(), key=lambda row: parse_time(row["timestamp"]))
        temporary = folder / ".saved-app-exceptions-input.log"
        try:
            with temporary.open("w", encoding="utf-8") as stream:
                for row in candidates:
                    stream.write(format_record(row))
            events = extract_exceptions(temporary, folder)
            for event in events:
                event["source"] = str(output / "application-log-sources.json")
            (folder / "app-exceptions-summary.json").write_text(json.dumps(events, ensure_ascii=False, indent=2), encoding="utf-8")
            results[display] = len(events)
        finally:
            temporary.unlink(missing_ok=True)
        # Give each original iOS crash report its matching managed stack, when available.
        from crash_export import report_objects
        stacks = (folder / "app-exceptions.log").read_text(encoding="utf-8")
        import re
        blocks = {int(match[1]): match[0] for match in re.finditer(r"^===== 应用异常事件 (\d+).*?(?=^===== 应用异常事件 |\Z)", stacks, re.MULTILINE | re.DOTALL)}
        for native in folder.glob("*.ips"):
            try:
                objects = report_objects(native.read_text(encoding="utf-8"))
                if not objects:
                    continue
                stamp = parse_time(objects[0].get("timestamp") or objects[-1]["captureTime"])
                pid = str(objects[-1].get("pid", objects[-1].get("procPid", "")))
                matches = [event for event in events if abs((parse_time(event["timestamp"]) - stamp).total_seconds()) <= 10
                           and (not pid or event["pid"] == pid)]
                if matches:
                    native.with_suffix(".java.log").write_text("\n".join(blocks[event["event"]] for event in matches), encoding="utf-8")
            except (OSError, ValueError, KeyError):
                continue
    (output / "application-log-sources.json").write_text(json.dumps(
        {"udid": udid, "hours": hours, "start": start.isoformat(), "end": end.isoformat(),
         "application_exception_events": results, "sources": sources, "available_log_windows": coverage,
         "note": "只读取本地已有应用日志/索引，不重新解析归档。没有对应时段的日志时，无法从 .ips 凭空恢复 Java 业务栈。"},
        ensure_ascii=False, indent=2), encoding="utf-8")
    return results
