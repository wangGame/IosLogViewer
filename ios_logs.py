"""Read USB-connected iOS device logs on Windows."""

import argparse
import os
from pathlib import Path
import subprocess
import sys
from datetime import datetime


def main():
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    sys.stderr.reconfigure(encoding="utf-8", errors="replace")
    parser = argparse.ArgumentParser(description="通过 USB 查看 iOS 实时日志（Ctrl+C 停止）")
    parser.add_argument("--list", action="store_true", help="列出连接的设备")
    parser.add_argument("--udid", help="指定设备 UDID，多设备时使用")
    parser.add_argument("--process", help="只看指定进程，例如游戏的可执行文件名")
    parser.add_argument("--filter", action="append", default=[], help="关键词过滤，可重复指定，匹配任一关键词")
    parser.add_argument("--output", type=Path, help="日志保存路径，默认 logs/时间.log")
    args = parser.parse_args()
    try:
        import pymobiledevice3  # noqa: F401
    except ImportError:
        parser.exit(1, "缺少依赖，请运行 python -m pip install -r requirements.txt\n")
    command = [sys.executable, "-u", "-m", "pymobiledevice3"]
    if args.list:
        return subprocess.call(command + ["usbmux", "list"])
    command += ["syslog", "live"]
    if args.udid:
        command += ["--udid", args.udid]
    if args.process:
        command += ["--process-name", args.process]
    output = args.output or Path("logs") / datetime.now().strftime("ios-%Y%m%d-%H%M%S.log")
    output.parent.mkdir(parents=True, exist_ok=True)
    keywords = [keyword.casefold() for keyword in args.filter]
    env = dict(os.environ, PYTHONIOENCODING="utf-8", NO_COLOR="1")
    print(f"正在读取 iOS 日志，保存至 {output.resolve()}；Ctrl+C 停止。", flush=True)
    # Keep diagnostics on stderr so device/driver errors remain visible with filters.
    process = subprocess.Popen(command, stdout=subprocess.PIPE, text=True,
                               encoding="utf-8", errors="replace", env=env)
    try:
        with output.open("a", encoding="utf-8") as stream:
            for line in process.stdout:
                if not keywords or any(keyword in line.casefold() for keyword in keywords):
                    print(line, end="", flush=True)
                    stream.write(line)
                    stream.flush()
        return process.wait()
    except KeyboardInterrupt:
        print("\n已停止读取。")
        return 0
    finally:
        if process.poll() is None:
            process.terminate()
            try:
                process.wait(timeout=5)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait()


if __name__ == "__main__":
    sys.exit(main())
