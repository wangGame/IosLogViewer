import json
import os
from pathlib import Path
import queue
import subprocess
import threading
import re
import time
from datetime import datetime, timedelta, timezone
import tkinter as tk
from tkinter import ttk, filedialog, messagebox
from application_exceptions import extract_exceptions, is_exception
from history_tool import parse_time
from text_preview import MAX_PREVIEW_BYTES

BASE = Path(__file__).resolve().parent


def format_report(text):
    """IPS may contain a one-line JSON header followed by a JSON body."""
    decoder = json.JSONDecoder()
    remaining = text.lstrip()
    parts = []
    try:
        while remaining:
            value, end = decoder.raw_decode(remaining)
            parts.append(json.dumps(value, ensure_ascii=False, indent=2))
            remaining = remaining[end:].lstrip()
        return "\n\n".join(parts) or text
    except ValueError:
        return text


class CrashPanel:
    def __init__(self, parent, get_udid):
        self.get_udid = get_udid
        self.frame = ttk.Frame(parent, padding=10)
        self.paths = []
        self.local_reports = {}
        self.live_pending = None
        self.live_serial = 0
        self.report_udid = None
        self.busy = False
        self.events = queue.Queue()
        self.search = tk.StringVar()
        self.status = tk.StringVar(value="选择顶部设备，然后点击“读取报告列表”。列表包含崩溃、内存终止及系统诊断报告。")
        tools = ttk.Frame(self.frame)
        tools.pack(fill="x", pady=(0, 8))
        self.buttons = []
        for title, command in (("读取报告列表", self.load), ("查看选中报告", self.view), ("下载选中报告", self.download)):
            button = ttk.Button(tools, text=title, command=command)
            button.pack(side="left", padx=(0, 8))
            self.buttons.append(button)
        button = ttk.Button(tools, text="读取日志中的Java异常", command=self.import_java)
        button.pack(side="left", padx=(0, 8))
        self.buttons.append(button)
        ttk.Label(tools, text="应用名 / 文件名").pack(side="left", padx=6)
        entry = ttk.Entry(tools, textvariable=self.search, width=25)
        entry.pack(side="left")
        entry.bind("<Return>", lambda _: self.filter())
        ttk.Button(tools, text="筛选", command=self.filter).pack(side="left", padx=6)
        ttk.Label(self.frame, textvariable=self.status, wraplength=1100).pack(anchor="w", pady=(0, 8))
        split = ttk.Panedwindow(self.frame, orient="vertical")
        split.pack(fill="both", expand=True)
        table = ttk.Frame(split)
        split.add(table, weight=2)
        self.tree = ttk.Treeview(table, columns=("name", "path"), show="headings", selectmode="browse", height=10)
        self.tree.heading("name", text="iOS报告 / Java应用异常")
        self.tree.heading("path", text="来源：设备报告或本地应用日志")
        self.tree.column("name", width=550)
        self.tree.column("path", width=450)
        scroll = ttk.Scrollbar(table, command=self.tree.yview)
        self.tree.configure(yscrollcommand=scroll.set)
        self.tree.pack(side="left", fill="both", expand=True)
        scroll.pack(side="right", fill="y")
        self.tree.bind("<Double-1>", lambda _: self.view())
        detail = ttk.LabelFrame(split, text="报告内容（JSON 自动缩进，可选中复制）", padding=8)
        split.add(detail, weight=3)
        self.detail = tk.Text(detail, wrap="word", font=("Consolas", 11), state="disabled")
        scroll = ttk.Scrollbar(detail, command=self.detail.yview)
        self.detail.configure(yscrollcommand=scroll.set)
        self.detail.pack(side="left", fill="both", expand=True)
        scroll.pack(side="right", fill="y")
        self.frame.after(100, self.poll)

    def show(self, text):
        if len(text) >= MAX_PREVIEW_BYTES or len(text.encode("utf-8")) >= MAX_PREVIEW_BYTES:
            text = "文本达到或超过 1 MB，已禁止预览，避免工具卡顿。可查看较小的异常摘要文件。"
        self.detail.configure(state="normal")
        self.detail.delete("1.0", "end")
        self.detail.insert("1.0", text)
        self.detail.configure(state="disabled")

    def job(self, action, udid, path=None, output=None):
        if self.busy:
            return
        self.busy = True
        for button in self.buttons:
            button.configure(state="disabled")
        self.status.set("正在读取所选设备……")
        def work():
            try:
                command = [str(BASE / ".venv/Scripts/python.exe"), str(BASE / "crash_backend.py"), action, "--udid", udid]
                if path:
                    command += ["--path", path]
                if output:
                    command += ["--output", output]
                result = subprocess.run(command, capture_output=True, text=True, encoding="utf-8", errors="replace",
                                        timeout=120, env=dict(os.environ, PYTHONIOENCODING="utf-8"),
                                        creationflags=subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0)
                if result.returncode:
                    raise RuntimeError(result.stderr.strip() or "读取失败，请检查设备连接和信任状态")
                if action == "list":
                    self.events.put(("locals", udid, self.cached_java_reports(udid), None))
                self.events.put((action, udid, json.loads(result.stdout), output))
            except Exception as error:
                self.events.put(("error", udid, str(error), None))
        threading.Thread(target=work, daemon=True).start()

    def capture_live(self, row):
        """Called on the UI thread for live app output: no archive download or parser."""
        if row.get("level") == "TOOL" or not is_exception(row.get("message", "")):
            return
        identity = (self.get_udid(), row["process"], row["pid"])
        if self.live_pending and self.live_pending["identity"] != identity:
            self.flush_live()
        if not self.live_pending:
            self.live_pending = {"identity": identity, "time": row["time"], "rows": []}
        self.live_pending["rows"].append(row)
        self.live_pending["updated"] = time.monotonic()

    def flush_live(self):
        pending = self.live_pending
        if not pending:
            return
        self.live_pending = None
        self.live_serial += 1
        udid, process, pid = pending["identity"]
        key = f'live:{udid}:{self.live_serial}'
        text = "来源：实时应用日志中的异常，未读取历史归档，也不是系统 .ips。\n\n"
        for row in pending["rows"]:
            text += f'{row["time"]} {row["process"]}[{row["pid"]}] <{row["level"]}>\n{row["message"]}\n\n'
        self.local_reports[key] = {"title": f'实时应用异常 · {process} · {pending["time"]}', "text": text,
                                   "source": f"实时设备日志 · {udid}", "timestamp": pending["time"], "live_udid": udid}
        try:
            import uuid
            folder = BASE / "logs/live-exceptions"
            folder.mkdir(parents=True, exist_ok=True)
            (folder / (uuid.uuid4().hex + ".json")).write_text(json.dumps(
                {"udid": udid, "process": process, "pid": pid, "timestamp": pending["time"], "rows": pending["rows"]},
                ensure_ascii=False), encoding="utf-8")
        except OSError as error:
            self.status.set(f"实时异常已显示，但保存失败：{error}")
        self.paths.append(key)
        self.filter()

    def load(self):
        udid = self.get_udid()
        if not udid:
            messagebox.showinfo("选择设备", "请先在窗口顶部刷新并选择设备。")
            return
        self.job("list", udid)

    def local_entries(self, summary_path):
        summary_path = Path(summary_path)
        events = json.loads(summary_path.read_text(encoding="utf-8"))
        stacks = (summary_path.parent / "app-exceptions.log").read_text(encoding="utf-8")
        blocks = re.split(r"(?=^===== 应用异常事件 )", stacks, flags=re.MULTILINE)
        by_number = {}
        for block in blocks:
            match = re.match(r"===== 应用异常事件 (\d+)", block)
            if match:
                by_number[int(match[1])] = block
        reports = {}
        for event in events:
            key = f'local:{summary_path.resolve()}:{event["event"]}'
            reports[key] = {"title": f'Java异常 · {event["process"]} · {event["timestamp"]}',
                            "text": "来源：应用日志（不是系统 .ips）。\n\n" + by_number.get(event["event"], json.dumps(event, ensure_ascii=False, indent=2)),
                            "source": event["source"], "timestamp": event["timestamp"]}
        return reports

    def cached_java_reports(self, udid):
        # Only read existing small summaries; never parse an archive or scan giant total logs here.
        found = {}
        seen = set()
        cutoff = datetime.now(timezone.utc) - timedelta(hours=24)
        paths = sorted((BASE / "exports").glob("*/parsed/appname-*/app-exceptions-summary.json"),
                       key=lambda path: path.stat().st_mtime, reverse=True)
        paths += list((BASE / "exports").glob("*/crashes/appname-*/app-exceptions-summary.json"))
        for path in paths:
            manifest = path.parents[2] / "export.json"
            if not manifest.exists():
                manifest = path.parents[1] / "application-log-sources.json"
                if not manifest.exists():
                    continue
            try:
                if json.loads(manifest.read_text(encoding="utf-8")).get("udid") != udid:
                    continue
                for key, report in self.local_entries(path).items():
                    stamp = parse_time(report["timestamp"])
                    signature = (report["title"], report["text"])
                    if stamp >= cutoff and signature not in seen:
                        found[key] = report
                        seen.add(signature)
            except (OSError, ValueError, KeyError):
                continue
        return found

    def import_java(self):
        if self.busy:
            return
        path = filedialog.askopenfilename(title="选择已有 app-all.log 或 app-default.log，直接提取，不解析归档",
                                          initialdir=str(BASE / "exports"), filetypes=[("应用日志", "*.log"), ("全部文件", "*.*")])
        if not path:
            return
        self.busy = True
        for button in self.buttons:
            button.configure(state="disabled")
        self.status.set("直接读取已有应用日志中的异常，不导出设备、不解析归档……")
        def work():
            try:
                # Standalone imports go to a separate generated directory, preserving input reports.
                output = BASE / "exports" / datetime.now().strftime("crash-java-%Y%m%d-%H%M%S-%f")
                extract_exceptions(path, output)
                reports = self.local_entries(output / "app-exceptions-summary.json")
                for report in reports.values():
                    report["imported"] = True
                self.events.put(("java", None, reports, str(output)))
            except Exception as error:
                self.events.put(("error", None, str(error), None))
        threading.Thread(target=work, daemon=True).start()

    def filter(self):
        children = self.tree.get_children()
        if children:
            self.tree.delete(*children)
        for index, path in enumerate(self.paths):
            local = self.local_reports.get(path)
            title = local["title"] if local else path.rsplit("/", 1)[-1]
            source = local["source"] if local else path
            if self.search.get().casefold() in (title + " " + source).casefold():
                self.tree.insert("", "end", iid=str(index), values=(title, source))

    def selected(self):
        selected = self.tree.selection()
        if not selected:
            messagebox.showinfo("选择报告", "请先选择一条报告。")
            return None
        path = self.paths[int(selected[0])]
        if path not in self.local_reports and self.get_udid() != self.report_udid:
            messagebox.showinfo("设备已更换", "请先读取当前设备的报告列表。")
            return None
        return path

    def view(self):
        path = self.selected()
        if path:
            if path in self.local_reports:
                self.show(self.local_reports[path]["text"])
                self.status.set("已直接打开 Java 异常栈；无需历史日志解析。")
            else:
                self.job("read", self.report_udid, path)

    def download(self):
        path = self.selected()
        if path:
            if path in self.local_reports:
                output = filedialog.asksaveasfilename(initialfile="app-java-exception.txt", defaultextension=".txt")
                if output:
                    Path(output).write_text(self.local_reports[path]["text"], encoding="utf-8")
                    self.status.set(f"已保存：{output}")
                return
            output = filedialog.asksaveasfilename(initialfile=path.rsplit("/", 1)[-1], filetypes=[("报告文件", "*.*")])
            if output:
                self.job("read", self.report_udid, path, output)

    def poll(self):
        if self.live_pending and time.monotonic() - self.live_pending["updated"] >= 2:
            self.flush_live()
        try:
            action, udid, data, output = self.events.get_nowait()
        except queue.Empty:
            self.frame.after(100, self.poll)
            return
        if action == "locals":
            preserved = {key: report for key, report in self.local_reports.items()
                         if report.get("imported") or report.get("live_udid") == udid}
            self.local_reports = dict(data, **preserved)
            self.frame.after(100, self.poll)
            return
        self.busy = False
        for button in self.buttons:
            button.configure(state="normal")
        if action == "list":
            self.paths = data + list(self.local_reports)
            self.report_udid = udid
            self.filter()
            self.show("")
            self.status.set(f"设备报告 {len(data)} 份，已有日志中的 Java 异常 {len(self.local_reports)} 条。双击查看。" if self.paths
                            else "设备中没有找到已归档的报告；刚发生的崩溃可能需要等待设备生成报告后再刷新。")
        elif action == "java":
            native_paths = [path for path in self.paths if path not in self.local_reports]
            self.local_reports.update(data)
            self.paths = native_paths + list(self.local_reports)
            self.filter()
            self.status.set(f"直接提取到 {len(data)} 条 Java/运行时异常；没有执行归档解析。")
            if data:
                first = next(iter(data))
                self.search.set("")
                self.filter()
                self.tree.selection_set(str(self.paths.index(first)))
                self.show(data[first]["text"])
            else:
                self.show("所选应用日志未识别到异常；不代表应用没有崩溃。")
        elif action == "read":
            text = data["text"]
            if data.get("too_large"):
                self.show(text)
                self.status.set("文件达到或超过 1 MB，不加载预览。" if not output else f"已保存至 {output}；文件太大，不预览。")
                self.frame.after(100, self.poll)
                return
            self.show(format_report(text) if len(text.encode("utf-8")) < MAX_PREVIEW_BYTES else text)
            self.status.set(f"已保存至 {output}" if output else "报告已加载。具体代码定位可能需要该版本的 dSYM。")
        else:
            self.status.set("读取失败，详情见下方。")
            self.show(data)
        self.frame.after(100, self.poll)
