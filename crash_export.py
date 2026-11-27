"""Fetch selected apps' saved crash reports without parsing system logs."""
import argparse
import asyncio
from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
from history_tool import safe_name, parse_time, app_identity, validate_hours


def report_objects(text):
    decoder, remaining, objects = json.JSONDecoder(), text.lstrip(), []
    try:
        while remaining:
            value, end = decoder.raw_decode(remaining)
            if isinstance(value, dict):
                objects.append(value)
            remaining = remaining[end:].lstrip()
    except ValueError:
        pass
    return objects


def explain_report(text):
    objects = report_objects(text)
    header = objects[0] if objects else {}
    body = objects[-1] if objects else {}
    lines = [f'应用：{body.get("procName", header.get("app_name", "未知"))}',
             f'时间：{body.get("captureTime", header.get("timestamp", "未知"))}',
             f'报告类型：{header.get("bug_type", "未知")}',
             f'异常：{json.dumps(body.get("exception", {}), ensure_ascii=False)}',
             f'终止原因：{json.dumps(body.get("termination", {}), ensure_ascii=False)}']
    if body.get("asi"):
        lines.append("应用补充信息：" + json.dumps(body["asi"], ensure_ascii=False))
    threads = body.get("threads") or []
    fault = body.get("faultingThread")
    for index, thread in enumerate(threads):
        if thread.get("triggered") or index == fault:
            lines.append(f"崩溃线程 {index}：")
            images = body.get("usedImages") or []
            for frame in thread.get("frames", [])[:20]:
                image_index = frame.get("imageIndex", -1)
                image = images[image_index].get("name", "") if 0 <= image_index < len(images) else ""
                lines.append(f'  {image} {frame.get("symbol", "未符号化")} + {frame.get("imageOffset", frame.get("symbolLocation", ""))}')
    lines.append("说明：这是报告字段摘要。定位游戏代码行可能需要对应版本的 dSYM；ERROR 日志本身不等于崩溃原因。")
    return "\n".join(lines)


async def export_crashes(udid, output, apps, hours=24):
    hours = validate_hours(hours)
    from pymobiledevice3.lockdown import create_using_usbmux
    from pymobiledevice3.services.crash_reports import CrashReportsManager
    output = Path(output)
    output.mkdir(parents=True, exist_ok=True)
    selected = {}
    for spec in apps:
        display, process, _, bundle_id = app_identity(spec)
        selected.setdefault(process.casefold(), []).append((display, bundle_id))
    now = datetime.now(timezone.utc)
    cutoff = now - timedelta(hours=hours)
    result = {name: [] for names in selected.values() for name, _ in names}
    async with await create_using_usbmux(serial=udid) as device:
        async with CrashReportsManager(device) as manager:
            for path in await manager.ls("/", depth=-1):
                filename = path.rsplit("/", 1)[-1]
                lower = filename.casefold()
                matches = [process for process in selected if lower.startswith((process + "-", process + "."))]
                jetsam = lower.startswith("jetsamevent-")
                if not (matches or jetsam) or not lower.endswith((".ips", ".crash")):
                    continue
                raw_data = await manager.afc.get_file_contents(path)
                text = raw_data.decode("utf-8", errors="replace")
                objects = report_objects(text)
                if objects:
                    timestamp = objects[0].get("timestamp") or objects[-1].get("captureTime")
                    if timestamp:
                        try:
                            if not cutoff <= parse_time(timestamp) <= now:
                                continue
                        except ValueError:
                            pass
                if jetsam:
                    # Include a memory-pressure report only when one of the selected processes is listed.
                    listed = {str(p.get("name", "")).casefold() for obj in objects for p in obj.get("processes", [])}
                    matches = [process for process in selected if process in listed]
                for process in matches:
                    for name, bundle_id in selected[process]:
                        actual_bundle = next((obj.get("bundleID") or obj.get("bundleInfo", {}).get("CFBundleIdentifier") for obj in objects
                                              if obj.get("bundleID") or obj.get("bundleInfo", {}).get("CFBundleIdentifier")), None)
                        if not jetsam and bundle_id and actual_bundle and bundle_id != actual_bundle:
                            continue
                        folder = output / ("appname-" + safe_name(name))
                        folder.mkdir(exist_ok=True)
                        report_path = folder / safe_name(filename)
                        if report_path.exists():
                            import hashlib
                            report_path = folder / (hashlib.sha256(path.encode()).hexdigest()[:8] + "-" + safe_name(filename))
                        report_path.write_bytes(raw_data)
                        summary = explain_report(text)
                        if jetsam:
                            summary = "内存压力报告：出现应用名字不等于该应用被系统终止，请检查报告中的 reason 等字段。\n" + summary
                        report_path.with_suffix(".summary.txt").write_text(summary, encoding="utf-8")
                        result[name].append(str(report_path))
    (output / "crash-summary.json").write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
    from crash_application_logs import collect_saved_exceptions
    collect_saved_exceptions(udid, output, apps, hours)
    return result


if __name__ == "__main__":
    import sys
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    parser = argparse.ArgumentParser()
    parser.add_argument("--udid", required=True)
    parser.add_argument("--output", required=True)
    parser.add_argument("--apps", required=True)
    parser.add_argument("--hours", type=validate_hours, default=24)
    args = parser.parse_args()
    print(json.dumps(asyncio.run(export_crashes(args.udid, args.output, json.loads(args.apps), args.hours)), ensure_ascii=False))
