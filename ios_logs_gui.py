"""Structured iOS log viewer, using only the standard library for the UI."""
import json
import os
from pathlib import Path
import queue
import re
import subprocess
import sys
import threading
import tkinter as tk
from tkinter import ttk, filedialog, messagebox
from datetime import datetime
from collections import deque
from crash_panel import CrashPanel
from history_panel import HistoryPanel

BASE = Path(__file__).resolve().parent
ANSI = re.compile(r"\x1b\[[0-9;]*[A-Za-z]")


def is_current_log(row, started_at):
    """Keep buffered older entries on disk only; preserve unknown-time diagnostics."""
    try:
        timestamp = datetime.fromisoformat(row["time"].replace("Z", "+00:00"))
        # os_trace timestamps without an offset use the device's local wall clock.
        if timestamp.tzinfo is None:
            return timestamp >= started_at.replace(tzinfo=None)
        return timestamp >= started_at
    except (ValueError, KeyError, TypeError):
        return True


def parse_line(line, diagnostic=False):
    line = ANSI.sub("", line).strip()
    try:
        data = json.loads(line)
        if not isinstance(data, dict) or "message" not in data:
            raise ValueError()
        label = data.get("label") or {}
        return {
            "time": str(data.get("timestamp", "")),
            "process": str(data.get("filename", "")).rsplit("/", 1)[-1],
            "process_path": str(data.get("filename", "")),
            "pid": str(data.get("pid", "")),
            "level": str(data.get("level", "UNKNOWN")).upper(),
            "category": " / ".join(str(label[k]) for k in ("subsystem", "category") if label.get(k)),
            "message": str(data["message"]),
        }
    except (ValueError, TypeError):
        return {"time": datetime.now().isoformat(timespec="seconds"), "process": "采集工具",
                "pid": "", "level": "TOOL", "category": "连接诊断" if diagnostic else "原始输出",
                "message": line}


class Viewer:
    def __init__(self, root):
        self.root = root
        root.title("iOS 日志查看器")
        root.geometry("1250x780")
        root.minsize(920, 580)
        self.process = None
        self.events = queue.Queue(maxsize=10000)
        self.rows = deque(maxlen=5000)
        self.serial = 0
        self.running = False
        self.udid = tk.StringVar()
        self.device_names = {}
        self.device_label = tk.StringVar()
        self.discovering = False
        self.initial_discovery = True
        self.app = tk.StringVar()
        self.search = tk.StringVar()
        self.level = tk.StringVar(value="全部")
        self.follow = tk.BooleanVar(value=True)
        self.status = tk.StringVar(value="USB 连接并信任设备后，点击开始。界面保留最近 5000 条，完整日志自动存盘。")
        style = ttk.Style()
        style.theme_use("clam")
        style.configure("Treeview", font=("Microsoft YaHei UI", 10), rowheight=30,
                        background="#ffffff", fieldbackground="#ffffff")
        style.configure("Treeview.Heading", font=("Microsoft YaHei UI", 10, "bold"), padding=8)
        style.configure("TButton", padding=(12, 7))
        panel = ttk.Frame(root, padding=14)
        panel.pack(fill="both", expand=True)
        ttk.Label(panel, text="iOS 日志查看器", font=("Microsoft YaHei UI", 20, "bold")).pack(anchor="w")
        toolbar = ttk.Frame(panel)
        toolbar.pack(fill="x", pady=12)
        ttk.Label(toolbar, text="设备").pack(side="left")
        self.device_box = ttk.Combobox(toolbar, textvariable=self.device_label, state="readonly", width=38)
        self.device_box.pack(side="left", padx=6)
        self.device_box.bind("<<ComboboxSelected>>", self.choose_device)
        self.refresh_button = ttk.Button(toolbar, text="刷新设备", command=self.refresh_devices)
        self.refresh_button.pack(side="left", padx=4)
        ttk.Label(toolbar, text="应用进程（可空）").pack(side="left")
        ttk.Entry(toolbar, textvariable=self.app, width=20).pack(side="left", padx=6)
        self.start_button = ttk.Button(toolbar, text="开始采集", command=self.start)
        self.start_button.pack(side="left", padx=4)
        ttk.Button(toolbar, text="停止", command=self.stop).pack(side="left", padx=4)
        notebook = ttk.Notebook(panel)
        notebook.pack(fill="both", expand=True)
        live = ttk.Frame(notebook, padding=8)
        notebook.add(live, text="实时日志")
        self.crash_panel = CrashPanel(notebook, self.udid.get)
        notebook.add(self.crash_panel.frame, text="崩溃报告")
        self.history_panel = HistoryPanel(notebook, self.udid.get)
        notebook.add(self.history_panel.frame, text="历史日志与崩溃")
        filters = ttk.Frame(live)
        filters.pack(fill="x", pady=(0, 12))
        ttk.Label(filters, text="级别").pack(side="left")
        box = ttk.Combobox(filters, textvariable=self.level, state="readonly", width=14,
                           values=("全部", "错误 / 严重", "ERROR", "FAULT", "INFO", "DEBUG", "NOTICE", "USER_ACTION", "TOOL"))
        box.pack(side="left", padx=6)
        box.bind("<<ComboboxSelected>>", lambda _: self.refresh())
        ttk.Label(filters, text="搜索（内容 / 进程 / 分类）").pack(side="left", padx=6)
        entry = ttk.Entry(filters, textvariable=self.search, width=30)
        entry.pack(side="left", padx=6)
        entry.bind("<Return>", lambda _: self.refresh())
        ttk.Button(filters, text="筛选", command=self.refresh).pack(side="left")
        ttk.Checkbutton(filters, text="自动滚动", variable=self.follow).pack(side="left", padx=12)
        ttk.Button(filters, text="清空列表", command=self.clear).pack(side="right")
        ttk.Button(filters, text="导出当前筛选", command=self.export).pack(side="right", padx=6)
        split = ttk.Panedwindow(live, orient="vertical")
        split.pack(fill="both", expand=True)
        table = ttk.Frame(split)
        split.add(table, weight=4)
        columns = ("time", "process", "pid", "level", "category", "message")
        self.tree = ttk.Treeview(table, columns=columns, show="headings", selectmode="browse")
        for name, title, width in zip(columns, ("时间", "进程", "PID", "级别", "分类 / 子系统", "日志内容"),
                                      (175, 140, 65, 95, 200, 500)):
            self.tree.heading(name, text=title)
            self.tree.column(name, width=width, minwidth=50, stretch=name in ("category", "message"))
        scrollbar = ttk.Scrollbar(table, command=self.tree.yview)
        horizontal = ttk.Scrollbar(table, orient="horizontal", command=self.tree.xview)
        self.tree.configure(yscrollcommand=scrollbar.set, xscrollcommand=horizontal.set)
        self.tree.grid(row=0, column=0, sticky="nsew")
        scrollbar.grid(row=0, column=1, sticky="ns")
        horizontal.grid(row=1, column=0, sticky="ew")
        table.rowconfigure(0, weight=1)
        table.columnconfigure(0, weight=1)
        for level, fg, bg in (("ERROR", "#b42318", "#fff0ee"), ("FAULT", "#9f1239", "#ffe4e6"),
                              ("INFO", "#155e75", "#f0f9ff"), ("DEBUG", "#64748b", "#f8fafc"),
                              ("NOTICE", "#166534", "#f0fdf4"), ("TOOL", "#92400e", "#fffbeb")):
            self.tree.tag_configure(level, foreground=fg, background=bg)
        detail = ttk.LabelFrame(split, text="完整内容（点击日志查看，可选中复制）", padding=8)
        split.add(detail, weight=1)
        self.detail = tk.Text(detail, height=7, wrap="word", font=("Microsoft YaHei UI", 11), relief="flat")
        self.detail.pack(fill="both", expand=True)
        self.detail.configure(state="disabled")
        self.tree.bind("<<TreeviewSelect>>", self.select)
        ttk.Label(panel, textvariable=self.status, wraplength=1150).pack(anchor="w", pady=(10, 0))
        root.protocol("WM_DELETE_WINDOW", self.close)
        root.after(100, self.poll)
        self.set_detail("正在准备连接 iPhone/iPad……\n请用 USB 连接设备，解锁，并在手机上选择“信任此电脑”。\n连接失败的原因会显示在这里。")
        root.after(600, self.refresh_devices)

    def choose_device(self, _=None):
        self.udid.set(self.device_names.get(self.device_label.get(), ""))
        self.status.set("已选择设备，点击开始采集。")

    def refresh_devices(self):
        if self.running:
            messagebox.showinfo("先停止采集", "切换设备前请先点击停止，等待采集结束后刷新设备。")
            return
        if self.discovering:
            return
        self.discovering = True
        self.refresh_button.configure(state="disabled")
        self.status.set("正在查找已连接设备……")
        def discover():
            try:
                result = subprocess.run(
                    [str(BASE / ".venv" / "Scripts" / "python.exe"), "-m", "pymobiledevice3", "usbmux", "list"],
                    capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=45,
                    env=dict(os.environ, PYTHONIOENCODING="utf-8", NO_COLOR="1"),
                    creationflags=subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0)
                if result.returncode:
                    raise RuntimeError(ANSI.sub("", result.stderr).strip() or "查询设备失败")
                devices = json.loads(result.stdout)
                if not isinstance(devices, list):
                    raise ValueError("设备列表格式不正确")
                self.events.put(("devices", devices))
            except Exception as error:
                self.events.put(("device_error", str(error)))
        threading.Thread(target=discover, daemon=True).start()

    def update_devices(self, devices):
        previous = self.udid.get()
        self.device_names = {}
        for device in devices:
            udid = device.get("UniqueDeviceID") or device.get("Identifier")
            if not udid:
                continue
            name = device.get("DeviceName") or device.get("DeviceClass", "iOS 设备")
            label = f'{name} · iOS {device.get("ProductVersion", "?")} · {device.get("ConnectionType", "USB")} · {udid}'
            self.device_names[label] = udid
        self.device_box.configure(values=list(self.device_names))
        selected = next((name for name, udid in self.device_names.items() if udid == previous), "")
        if not selected and len(self.device_names) == 1:
            selected = next(iter(self.device_names))
        self.device_label.set(selected)
        self.udid.set(self.device_names.get(selected, ""))
        self.discovering = False
        self.refresh_button.configure(state="normal")
        initial = self.initial_discovery
        self.initial_discovery = False
        if not self.device_names:
            self.status.set("没有发现设备。连接并信任手机后，点击刷新设备。")
            self.set_detail("没有发现设备。\n请检查 USB 连接、解锁设备并信任此电脑，然后点击上方“刷新设备”。")
        elif initial and len(self.device_names) == 1:
            self.start()
        else:
            self.status.set(f"发现 {len(self.device_names)} 台设备，请选择设备并点击开始采集。")

    def matches(self, row):
        level = self.level.get()
        if level == "错误 / 严重" and row["level"] not in ("ERROR", "FAULT"):
            return False
        if level not in ("全部", "错误 / 严重") and row["level"] != level:
            return False
        return self.search.get().casefold() in " ".join(row.values()).casefold()

    def insert(self, key, row):
        self.tree.insert("", "end", iid=str(key), values=(row["time"].replace("T", " "),
                         row["process"], row["pid"], row["level"], row["category"],
                         row["message"].replace("\n", " ⏎ ")), tags=(row["level"],))

    def add(self, row):
        if len(self.rows) == self.rows.maxlen:
            old, _ = self.rows[0]
            if self.tree.exists(str(old)):
                self.tree.delete(str(old))
        self.serial += 1
        self.rows.append((self.serial, row))
        if self.matches(row):
            self.insert(self.serial, row)

    def refresh(self):
        children = self.tree.get_children()
        if children:
            self.tree.delete(*children)
        for key, row in self.rows:
            if self.matches(row):
                self.insert(key, row)

    def clear(self):
        self.rows.clear()
        self.refresh()
        self.set_detail("")

    def set_detail(self, text):
        self.detail.configure(state="normal")
        self.detail.delete("1.0", "end")
        self.detail.insert("1.0", text)
        self.detail.configure(state="disabled")

    def select(self, _):
        selected = self.tree.selection()
        if selected:
            for key, row in self.rows:
                if str(key) == selected[0]:
                    self.set_detail(f'{row["time"]}  {row["process"]}[{row["pid"]}]  {row["level"]}\n'
                                    f'{row["category"]}\n\n{row["message"]}')
                    break

    def start(self):
        if self.running:
            return
        if not self.udid.get() or self.udid.get() not in self.device_names.values():
            messagebox.showinfo("选择设备", "请先刷新设备，并在下拉列表中选择一台设备。")
            return
        python = BASE / ".venv" / "Scripts" / "python.exe"
        if not python.exists():
            messagebox.showerror("缺少环境", "请先运行 start_logs.bat 安装依赖。")
            return
        command = [str(python), "-u", "-m", "pymobiledevice3", "syslog", "live", "--format", "json"]
        if self.udid.get().strip():
            command += ["--udid", self.udid.get().strip()]
        if self.app.get().strip():
            command += ["--process-name", self.app.get().strip()]
        try:
            started_at = datetime.now().astimezone()
            self.process = subprocess.Popen(command, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                            text=True, encoding="utf-8", errors="replace",
                                            env=dict(os.environ, PYTHONIOENCODING="utf-8", NO_COLOR="1"),
                                            creationflags=subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0)
        except OSError as error:
            messagebox.showerror("无法启动", str(error))
            return
        self.running = True
        self.clear()
        self.device_box.configure(state="disabled")
        self.refresh_button.configure(state="disabled")
        self.start_button.configure(state="disabled")
        self.status.set("正在连接设备……")
        threading.Thread(target=self.collect, args=(self.process, started_at), daemon=True).start()
        threading.Thread(target=self.collect_history, args=(self.udid.get(), started_at), daemon=True).start()

    def collect_history(self, udid, started_at):
        """Historical unified logs require a separate archive request, not live streaming."""
        directory = BASE / "logs"
        directory.mkdir(exist_ok=True)
        prefix = directory / started_at.strftime("history-%Y%m%d-%H%M%S-%f")
        archive = Path(str(prefix) + ".logarchive")
        manifest = Path(str(prefix) + ".json")
        info = {"udid": udid, "requested_at": started_at.isoformat(),
                "archive": str(archive), "status": "collecting",
                "format": "Apple unified log archive; not JSONL text"}
        try:
            manifest.write_text(json.dumps(info, ensure_ascii=False, indent=2), encoding="utf-8")
            result = subprocess.run(
                [str(BASE / ".venv/Scripts/python.exe"), "-m", "pymobiledevice3", "syslog", "collect",
                 str(archive), "--udid", udid],
                capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=300,
                env=dict(os.environ, PYTHONIOENCODING="utf-8", NO_COLOR="1"),
                creationflags=subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0)
            if result.returncode:
                raise RuntimeError(result.stderr.strip() or "设备历史归档导出失败")
            files = [p for p in archive.rglob("*") if p.is_file()]
            if not files:
                raise RuntimeError("设备返回了空历史归档")
            info.update(status="complete", files=len(files), bytes=sum(p.stat().st_size for p in files))
            self.events.put(("status", f"历史日志已另存为 {archive}；实时日志仍保存在 JSONL。"))
        except Exception as error:
            info.update(status="failed", error=str(error))
            self.events.put(("status", f"历史日志导出失败：{error}；实时采集不受影响。"))
        finally:
            manifest.write_text(json.dumps(info, ensure_ascii=False, indent=2), encoding="utf-8")

    def collect(self, process, started_at):
        try:
            log_dir = BASE / "logs"
            log_dir.mkdir(exist_ok=True)
            path = log_dir / datetime.now().strftime("ios-%Y%m%d-%H%M%S-%f.jsonl")
            self.events.put(("status", f"界面仅显示本次采集后的日志；通道返回的历史记录也保存至 {path}"))
            def diagnostics():
                for line in process.stderr:
                    if line.strip():
                        self.events.put(("row", parse_line(line, True)))
            thread = threading.Thread(target=diagnostics, daemon=True)
            thread.start()
            with path.open("w", encoding="utf-8") as output:
                for line in process.stdout:
                    if line.strip():
                        row = parse_line(line)
                        output.write(json.dumps(row, ensure_ascii=False) + "\n")
                        output.flush()
                        if is_current_log(row, started_at):
                            self.events.put(("row", row))
            code = process.wait()
            thread.join(timeout=2)
            self.events.put(("done", f"采集已结束（退出码 {code}）。日志：{path}"))
        except Exception as error:
            if process.poll() is None:
                process.terminate()
            self.events.put(("done", f"采集失败：{error}"))

    def poll(self):
        for _ in range(300):
            try:
                kind, value = self.events.get_nowait()
            except queue.Empty:
                break
            if kind == "devices":
                self.update_devices(value)
            elif kind == "device_error":
                self.discovering = False
                self.initial_discovery = False
                self.refresh_button.configure(state="normal")
                self.status.set(f"查询设备失败：{value}")
                self.set_detail(value)
            elif kind == "row":
                self.add(value)
                self.crash_panel.capture_live(value)
                if value["level"] == "TOOL":
                    self.status.set(value["message"])
                    self.set_detail(value["message"])
            else:
                self.status.set(value)
                if kind == "done":
                    self.running = False
                    self.start_button.configure(state="normal")
                    self.device_box.configure(state="readonly")
                    self.refresh_button.configure(state="normal")
        children = self.tree.get_children()
        if self.follow.get() and children:
            self.tree.see(children[-1])
        self.root.after(100, self.poll)

    def stop(self):
        if self.process and self.process.poll() is None:
            self.process.terminate()
            self.status.set("正在停止采集……")

    def export(self):
        path = filedialog.asksaveasfilename(defaultextension=".txt", filetypes=[("文本日志", "*.txt")])
        if path:
            try:
                with open(path, "w", encoding="utf-8") as output:
                    for _, row in self.rows:
                        if self.matches(row):
                            output.write(f'{row["time"]} {row["process"]}[{row["pid"]}] '
                                         f'<{row["level"]}> {row["category"]}\n{row["message"]}\n\n')
                self.status.set(f"已导出当前筛选：{path}")
            except OSError as error:
                messagebox.showerror("导出失败", str(error))

    def close(self):
        if self.history_panel.busy:
            messagebox.showinfo("历史日志正在处理", "正在导出或解析历史日志，请等待完成后关闭窗口，避免输出不完整。")
            return
        self.stop()
        self.root.destroy()


if __name__ == "__main__":
    try:
        root = tk.Tk()
        Viewer(root)
        root.deiconify()
        root.lift()
        root.mainloop()
    except Exception:
        import traceback
        error = traceback.format_exc()
        (BASE / "gui_error.log").write_text(error, encoding="utf-8")
        if os.name == "nt":
            import ctypes
            ctypes.windll.user32.MessageBoxW(0, error, "iOS 日志窗口启动失败", 0x10)
        else:
            raise
