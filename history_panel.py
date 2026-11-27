"""Application picker and cached log/crash export."""
from datetime import datetime
import json
import os
from pathlib import Path
import queue
import subprocess
import threading
import tkinter as tk
from tkinter import ttk, filedialog, messagebox
from history_tool import BASE, export_24h, parse_time, run_command, check_cancel, TaskCancelled, validate_hours
from history_index import prepare_index, list_index_apps, parse_selected
from text_preview import TextPreview


class HistoryPanel:
    def __init__(self, parent, get_udid):
        self.get_udid = get_udid
        self.frame = ttk.Frame(parent, padding=12)
        self.output, self.search = tk.StringVar(), tk.StringVar()
        self.hours = tk.StringVar(value="24")
        self.include_system = tk.BooleanVar()
        self.busy, self.catalog_udid, self.archive = False, None, None
        self.events, self.catalog, self.checked, self.buttons = queue.Queue(), [], set(), []
        self.cancel = threading.Event()
        ttk.Label(self.frame, text="游戏日志与崩溃诊断", font=("Microsoft YaHei UI", 16, "bold")).pack(anchor="w")
        ttk.Label(self.frame, text="先读取应用列表并勾选。只查崩溃可直接下载报告，不必解析系统日志。").pack(anchor="w", pady=6)
        duration = ttk.Frame(self.frame)
        duration.pack(fill="x", pady=4)
        ttk.Label(duration, text="查看最近").pack(side="left")
        self.hours_entry = ttk.Entry(duration, textvariable=self.hours, width=10)
        self.hours_entry.pack(side="left", padx=6)
        ttk.Label(duration, text="小时（支持小数，例如 0.5 = 30 分钟）").pack(side="left")
        row = ttk.Frame(self.frame)
        row.pack(fill="x", pady=6)
        for title, command in (("读取设备应用", self.load_device_apps), ("选择归档并列出应用", self.load_archive),
                               ("下载crash及Java异常", self.crashes)):
            self.button(row, title, command)
        ttk.Label(row, text="搜索").pack(side="left")
        entry = ttk.Entry(row, textvariable=self.search, width=20)
        entry.pack(side="left", padx=6)
        entry.bind("<KeyRelease>", lambda _: self.filter())
        ttk.Checkbutton(row, text="含系统应用", variable=self.include_system, command=self.filter).pack(side="left")
        table = ttk.Frame(self.frame)
        table.pack(fill="x", pady=5)
        self.tree = ttk.Treeview(table, columns=("check", "name", "exe", "bundle", "count"), show="headings", height=8)
        for column, title, width in (("check", "勾选", 55), ("name", "应用名称", 190), ("exe", "真实进程名", 190),
                                      ("bundle", "Bundle ID / 来源", 350), ("count", "归档记录数", 100)):
            self.tree.heading(column, text=title)
            self.tree.column(column, width=width, minwidth=45, stretch=column in ("name", "bundle"))
        self.tree.pack(side="left", fill="x", expand=True)
        scroll = ttk.Scrollbar(table, command=self.tree.yview)
        scroll.pack(side="right", fill="y")
        self.tree.configure(yscrollcommand=scroll.set)
        self.tree.bind("<ButtonRelease-1>", self.toggle)
        self.tree.bind("<space>", self.toggle)
        self.selected_label = tk.StringVar(value="已勾选 0 个应用")
        ttk.Label(self.frame, textvariable=self.selected_label).pack(anchor="w")
        row = ttk.Frame(self.frame)
        row.pack(fill="x", pady=8)
        self.button(row, "导出并解析所选时长", self.export)
        self.button(row, "从当前归档提取所选应用", self.parse)
        self.stop_button = ttk.Button(row, text="停止解析", command=self.stop, state="disabled")
        self.stop_button.pack(side="left", padx=(0, 8))
        ttk.Button(row, text="打开输出文件夹", command=self.open_output).pack(side="left")
        ttk.Button(row, text="查看应用异常摘要", command=self.open_exceptions).pack(side="left", padx=8)
        ttk.Entry(self.frame, textvariable=self.output, state="readonly").pack(fill="x", pady=4)
        self.progress = ttk.Progressbar(self.frame, mode="indeterminate")
        self.progress.pack(fill="x", pady=5)
        self.results = ttk.Notebook(self.frame)
        self.results.pack(fill="both", expand=True)
        activity = ttk.Frame(self.results)
        self.results.add(activity, text="处理进度")
        self.preview = TextPreview(self.results)
        self.results.add(self.preview.frame, text="导出文本预览")
        self.detail = tk.Text(activity, height=8, wrap="word", font=("Microsoft YaHei UI", 10), state="disabled")
        self.detail.pack(fill="both", expand=True)
        self.log("只生成选中应用日志。app-exceptions.log 提取 Java 异常和完整栈（包含 DEFAULT 级别）；app-exceptions-summary.txt 查看摘要，app-exception-context.log 查看前后文。系统 .ips 报告继续保留。")
        self.frame.after(150, self.poll)

    def button(self, row, title, command):
        button = ttk.Button(row, text=title, command=command)
        button.pack(side="left", padx=(0, 8))
        self.buttons.append(button)

    def log(self, text):
        self.detail.configure(state="normal")
        self.detail.insert("end", text + "\n")
        self.detail.see("end")
        self.detail.configure(state="disabled")

    def filter(self):
        children = self.tree.get_children()
        if children:
            self.tree.delete(*children)
        term = self.search.get().casefold()
        for index, app in enumerate(self.catalog):
            if app.get("type") == "System" and not self.include_system.get():
                continue
            if term not in " ".join(str(app.get(k, "")) for k in ("name", "executable", "bundle_id")).casefold():
                continue
            self.tree.insert("", "end", iid=str(index), values=("☑" if index in self.checked else "☐",
                             app["name"], app["executable"] or "未提供（不可选）", app.get("bundle_id") or "归档真实进程",
                             app.get("count", "—")))
        names = [str(self.catalog[i]["name"]) for i in sorted(self.checked)]
        self.selected_label.set(f"已勾选 {len(names)} 个：" + "、".join(names))

    def toggle(self, event):
        if self.busy:
            return
        row = next(iter(self.tree.selection()), "") if getattr(event, "keysym", "") == "space" else self.tree.identify_row(event.y)
        if not row:
            return
        index = int(row)
        if not self.catalog[index]["executable"]:
            messagebox.showinfo("无法确定进程", "设备未提供真实进程名，请用归档应用列表选择，避免猜测。")
            return
        if index in self.checked:
            self.checked.remove(index)
        else:
            self.checked.add(index)
        self.filter()

        if self.tree.exists(str(index)):
            self.tree.selection_set(str(index))
            self.tree.focus(str(index))

    def selections(self):
        if not self.checked:
            messagebox.showinfo("勾选应用", "请先读取应用列表，并点击应用行勾选。")
            return None
        specs = []
        for index in sorted(self.checked):
            app = self.catalog[index]
            name = str(app["name"])
            if sum(other["name"] == app["name"] for other in self.catalog) > 1:
                name += "-" + (app.get("bundle_id") or app["executable"])
            specs.append(dict(app, name=name))
        return specs

    def destination(self):
        return BASE / "exports" / datetime.now().strftime("game-diagnostics-%Y%m%d-%H%M%S-%f")

    def start(self, task, output=None):
        if self.busy:
            return
        self.busy = True
        self.hours_entry.configure(state="disabled")
        self.cancel = threading.Event()
        self.stop_button.configure(state="normal", text="停止解析")
        if output:
            self.output.set(str(output))
        for button in self.buttons:
            button.configure(state="disabled")
        self.progress.start()
        def worker():
            try:
                task(lambda text: self.events.put(("log", text)))
                self.events.put(("done", "完成。"))
            except TaskCancelled as error:
                if output and Path(output).is_dir():
                    (Path(output) / "CANCELLED.txt").write_text("此任务被停止，输出可能不完整。请重新运行到新目录。\n", encoding="utf-8")
                self.events.put(("cancelled", str(error)))
            except Exception as error:
                self.events.put(("error", str(error)))
        threading.Thread(target=worker, daemon=True).start()

    def backend(self, script, arguments, timeout=120):
        result = run_command([str(BASE / ".venv/Scripts/python.exe"), str(BASE / script), *arguments],
                             cancel=self.cancel, timeout=timeout)
        check_cancel(self.cancel)
        return json.loads(result)

    def stop(self):
        if self.busy:
            self.cancel.set()
            self.stop_button.configure(state="disabled", text="正在停止…")
            self.log("正在停止后台进程并清理未完成的索引，请稍候……")

    def load_device_apps(self):
        udid = self.get_udid()
        if not udid:
            messagebox.showinfo("选择设备", "请先在顶部刷新并选择设备。")
            return
        def task(progress):
            progress("正在读取设备上的名称、真实进程名和 Bundle ID……")
            self.events.put(("catalog", (self.backend("app_catalog.py", ["--udid", udid]), udid, None)))
        self.start(task)

    def load_archive(self):
        path = filedialog.askdirectory(title="选择 .logarchive；首次会建立可复用索引")
        if path:
            def task(progress):
                index = prepare_index(path, progress, cancel=self.cancel)
                self.events.put(("catalog", (list_index_apps(index), None, Path(path))))
            self.start(task)

    def request_hours(self):
        try:
            return validate_hours(self.hours.get())
        except ValueError as error:
            messagebox.showerror("时长不正确", str(error))
            self.hours_entry.focus_set()
            return None

    def crash_task(self, udid, output, apps, progress, hours=24):
        progress(f"先读取所选游戏近 {hours:g} 小时崩溃/内存压力报告……")
        result = self.backend("crash_export.py", ["--udid", udid, "--output", str(output), "--apps", json.dumps(apps), "--hours", str(hours)], 180)
        for name, paths in result.items():
            progress(f"{name}：{len(paths)} 份相关报告，原文和异常/线程摘要已保存。")
        sources = output / "application-log-sources.json"
        if sources.exists():
            counts = json.loads(sources.read_text(encoding="utf-8")).get("application_exception_events", {})
            for name, count in counts.items():
                progress(f"{name}：已从现有日志/缓存补入 {count} 个 Java/应用异常，保存在同一 crashes 目录，无需归档解析。")
        self.events.put(("preview", str(output)))

    def device_valid(self):
        udid = self.get_udid()
        if not udid or (self.catalog_udid and self.catalog_udid != udid):
            messagebox.showinfo("设备已更换", "请先选择当前设备并重新读取设备应用列表。")
            return None
        return udid

    def crashes(self):
        apps, udid = self.selections(), self.device_valid()
        if apps is not None and udid:
            hours = self.request_hours()
            if hours is None:
                return
            output = self.destination()
            self.start(lambda progress: self.crash_task(udid, output / "crashes", apps, progress, hours), output)

    def export(self):
        apps, udid = self.selections(), self.device_valid()
        if apps is None or not udid:
            return
        hours = self.request_hours()
        if hours is None:
            return
        output = self.destination()
        def task(progress):
            try:
                self.crash_task(udid, output / "crashes", apps, progress, hours)
            except TaskCancelled:
                raise
            except Exception as error:
                progress(f"崩溃报告读取失败：{error}；继续导出日志。")
            export_24h(udid, output, apps, progress, cancel=self.cancel, hours=hours)
            self.events.put(("archive", output / "device.logarchive"))
        self.start(task, output)

    def parse(self):
        apps = self.selections()
        if apps is None:
            return
        if self.archive is None:
            messagebox.showinfo("选择归档", "先选择归档并列出应用，或先完成一次导出。")
            return
        hours = self.request_hours()
        if hours is None:
            return
        archive, output = self.archive, self.destination()
        def task(progress):
            metadata = archive.parent / "export.json"
            end = parse_time(json.loads(metadata.read_text(encoding="utf-8"))["end"]) if metadata.exists() else None
            parse_selected(archive, output, apps, end=end, progress=progress, cancel=self.cancel, hours=hours)
        self.start(task, output)

    def open_output(self):
        if self.output.get() and Path(self.output.get()).is_dir():
            os.startfile(self.output.get())
        else:
            messagebox.showinfo("输出目录", "请先导出或解析日志。")

    def open_exceptions(self):
        directory = Path(self.output.get()) if self.output.get() else None
        if directory and directory.is_dir():
            self.preview.load(directory)
            self.results.select(self.preview.frame)
        else:
            messagebox.showinfo("应用日志异常", "请先导出，或在“导出文本预览”中选择已有导出目录。")

    def poll(self):
        while not self.events.empty():
            kind, text = self.events.get()
            if kind == "catalog":
                self.catalog, self.catalog_udid, self.archive = text
                self.checked.clear()
                self.search.set("")
                self.filter()
                self.log(f"已读取 {len(self.catalog)} 个应用，请勾选。")
            elif kind == "archive":
                self.archive = text
            elif kind == "preview":
                self.preview.load(text)
                self.results.select(self.preview.frame)
            else:
                self.log(("失败：" if kind == "error" else "") + text)
            if kind in ("done", "error", "cancelled"):
                self.busy = False
                self.hours_entry.configure(state="normal")
                self.progress.stop()
                self.stop_button.configure(state="disabled", text="停止解析")
                for button in self.buttons:
                    button.configure(state="normal")
                if kind == "done" and self.output.get() and Path(self.output.get()).is_dir():
                    self.preview.load(self.output.get())
                    self.results.select(self.preview.frame)
        self.frame.after(150, self.poll)
