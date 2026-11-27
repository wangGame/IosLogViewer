"""Bounded in-app text preview for exported crash and log files."""
from pathlib import Path
import queue
import threading
import tkinter as tk
from tkinter import ttk, filedialog

MAX_PREVIEW_BYTES = 1024 * 1024


class PreviewTooLarge(ValueError):
    pass


def read_preview(path):
    path = Path(path)
    if path.stat().st_size >= MAX_PREVIEW_BYTES:
        raise PreviewTooLarge("文件达到或超过 1 MB，已禁止加载，避免界面卡顿。")
    # Bound the read as well: the file may grow after the size check.
    with path.open("rb") as source:
        data = source.read(MAX_PREVIEW_BYTES)
    if len(data) >= MAX_PREVIEW_BYTES:
        raise PreviewTooLarge("文件读取过程中达到 1 MB，已禁止加载。")
    return data.decode("utf-8-sig", errors="replace")


class TextPreview:
    def __init__(self, parent):
        self.frame = ttk.Frame(parent, padding=6)
        self.folder = None
        self.paths = []
        self.events = queue.Queue()
        self.request_id = 0
        self.status = tk.StringVar(value="导出后可直接查看；仅预览小于 1 MB 的文本文件。")
        toolbar = ttk.Frame(self.frame)
        toolbar.pack(fill="x")
        ttk.Button(toolbar, text="打开已有导出目录", command=self.choose).pack(side="left")
        ttk.Button(toolbar, text="刷新文件", command=lambda: self.load(self.folder) if self.folder else None).pack(side="left", padx=6)
        ttk.Label(toolbar, textvariable=self.status, wraplength=850).pack(side="left", padx=8)
        split = ttk.Panedwindow(self.frame, orient="horizontal")
        split.pack(fill="both", expand=True, pady=(6, 0))
        files = ttk.Frame(split)
        split.add(files, weight=1)
        self.tree = ttk.Treeview(files, columns=("name", "size"), show="headings", height=8, selectmode="browse")
        self.tree.heading("name", text="导出文件")
        self.tree.heading("size", text="大小")
        self.tree.column("name", width=330)
        self.tree.column("size", width=90, stretch=False)
        scroll = ttk.Scrollbar(files, command=self.tree.yview)
        self.tree.configure(yscrollcommand=scroll.set)
        self.tree.pack(side="left", fill="both", expand=True)
        scroll.pack(side="right", fill="y")
        self.tree.bind("<<TreeviewSelect>>", self.selected)
        content = ttk.Frame(split)
        split.add(content, weight=2)
        self.text = tk.Text(content, wrap="word", height=8, font=("Consolas", 10), state="disabled")
        scroll = ttk.Scrollbar(content, command=self.text.yview)
        self.text.configure(yscrollcommand=scroll.set)
        self.text.pack(side="left", fill="both", expand=True)
        scroll.pack(side="right", fill="y")
        self.frame.after(100, self.poll)

    def show(self, text):
        self.text.configure(state="normal")
        self.text.delete("1.0", "end")
        self.text.insert("1.0", text)
        self.text.configure(state="disabled")

    def choose(self):
        folder = filedialog.askdirectory(title="选择导出目录或 crashes 文件夹")
        if folder:
            self.load(folder)

    def load(self, folder):
        self.request_id += 1
        root = Path(folder)
        self.folder = root
        if (root / "crashes").is_dir():
            root = root / "crashes"
        children = self.tree.get_children()
        if children:
            self.tree.delete(*children)
        self.show("")
        self.paths = sorted((path for path in root.rglob("*") if path.is_file() and
                             path.suffix.lower() in (".txt", ".log", ".ips", ".json", ".crash") and not path.name.startswith(".")),
                            key=lambda path: (path.name != "app-exceptions-summary.txt", str(path)))
        for index, path in enumerate(self.paths):
            size = path.stat().st_size
            label = f"{size / 1024:.1f} KB" if size < MAX_PREVIEW_BYTES else f"{size / MAX_PREVIEW_BYTES:.2f} MB（不预览）"
            self.tree.insert("", "end", iid=str(index), values=(str(path.relative_to(root)), label))
        self.status.set(f"{len(self.paths)} 个文件；点击文件预览，小于 1 MB 才加载。")
        if self.paths:
            self.tree.selection_set("0")

    def selected(self, _=None):
        selected = self.tree.selection()
        if not selected:
            return
        path = self.paths[int(selected[0])]
        self.request_id += 1
        request = self.request_id
        self.status.set(f"正在读取：{path.name}")
        self.show("")
        def read():
            try:
                text = read_preview(path)
                self.events.put((request, path.name, text, None))
            except (OSError, PreviewTooLarge) as error:
                self.events.put((request, path.name, None, str(error)))
        threading.Thread(target=read, daemon=True).start()

    def poll(self):
        while not self.events.empty():
            request, name, text, error = self.events.get()
            if request != self.request_id:
                continue
            if error:
                self.status.set(f"无法预览：{name}")
                self.show(error)
            else:
                self.status.set(name)
                self.show(text)
        self.frame.after(100, self.poll)
