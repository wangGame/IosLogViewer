"""Read-only device crash report access for the GUI subprocess."""
import argparse
import asyncio
import json
from pathlib import Path
from text_preview import MAX_PREVIEW_BYTES


async def run(args):
    from pymobiledevice3.lockdown import create_using_usbmux
    from pymobiledevice3.services.crash_reports import CrashReportsManager
    async with await create_using_usbmux(serial=args.udid) as device:
        async with CrashReportsManager(device) as manager:
            if args.action == "list":
                paths = await manager.ls("/", depth=-1)
                print(json.dumps(sorted([p for p in paths if p.lower().endswith(
                    (".ips", ".crash", ".panic", ".hang", ".spin", ".diag"))], reverse=True)))
            else:
                size = int((await manager.afc.stat(args.path))["st_size"])
                if size >= MAX_PREVIEW_BYTES and not args.output:
                    print(json.dumps({"text": "文件达到或超过 1 MB，已禁止加载预览。", "too_large": True, "size": size}, ensure_ascii=False))
                    return
                data = await manager.afc.get_file_contents(args.path)
                if args.output:
                    Path(args.output).write_bytes(data)
                too_large = len(data) >= MAX_PREVIEW_BYTES
                print(json.dumps({"text": "文件达到或超过 1 MB，不加载预览。" if too_large else data.decode("utf-8", errors="replace"),
                                  "too_large": too_large, "size": len(data)}, ensure_ascii=False))


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("action", choices=("list", "read"))
    parser.add_argument("--udid", required=True)
    parser.add_argument("--path")
    parser.add_argument("--output")
    asyncio.run(run(parser.parse_args()))
