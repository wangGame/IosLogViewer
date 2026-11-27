# Windows 查看 iOS 日志

## 推荐：只看游戏日志和崩溃原因

### 直接预览导出的 crash 文本

导出页面下方有“导出文本预览”：下载 crash 后自动列出文件，点击即可在工具里查看。
默认优先显示 Java 异常摘要；也可通过“打开已有导出目录”查看以前导出的结果。
仅加载 **小于 1 MB（1,048,576 字节）** 的文本，达到或超过该大小会显示提示，不读取到预览区。
文件读取在后台执行，并限制读取长度；切换文件后旧读取结果不会覆盖新选择。
crash 页面里的报告预览也应用相同的限制；较大的报告仍可下载保存，但不预览。

### 应用日志中的 Java 异常（新增）

崩溃报告页现在可直接查看这部分，不必重新导出和解析：

- 点击“读取报告列表”，在系统 .ips 列表中合并本设备已有日志提取出的 Java 异常摘要（不触发归档解析）。
- 点击“读取日志中的Java异常”，选择已有 `app-default.log` 或 `app-all.log`，直接提取并在 crash 页展示完整栈。
- 实时采集开启后，新的 Java/运行时异常会自动合并到 crash 页，连续栈输出安静约2秒后显示，无需历史解析。

没有实时捕获或已有日志/缓存时，系统 .ips 服务无法保证返回 Java 打印栈；工具不会假装能从 .ips 恢复未保存的普通日志。

“下载crash及Java异常”现在会把 Java 栈一起保存到同一个 `crashes/appname-应用名/`，不再只在界面显示。
来源包括实时采集保存的小型异常快照、已有单应用日志和已有压缩索引，不启动新的归档解析。
目录内有 `app-exceptions-summary.txt`、`app-exceptions.log`、`app-exception-context.log`，系统 `.ips` 原文仍保留。
按时间（相差最多10秒）和 PID 找到对应系统报告时，还生成同名 `.java.log`，例如 `Dominoes-2026-11-27-143947.java.log`。
`crashes/application-log-sources.json` 记录来源、窗口及提取数量；缺少相应时段日志时会显示0，不能据此恢复未保存的 Java 业务栈。

现在解析应用日志后，会额外提取所有级别（包括 DEFAULT）中的 Java/运行时异常和崩溃标记：

- `app-exceptions.log`：按事件合并的异常记录和完整栈、Caused by、Suppressed。
- `app-exceptions-summary.txt/json`：异常链及是否明确记录未捕获异常/应用终止。
- `app-exception-context.log`：异常事件及前后各最多10条普通日志。
- `app-message-errors.log`：消息里的 `[error]` 等文本错误标记，不依赖 iOS 的级别。

原有 `crashes/` 系统报告及 `app-error.log` 的 ERROR/FAULT 分类保留。应用自己打印的异常可能属于 DEFAULT，不能只靠 app-error.log 排查。
日志出现异常不一定代表进程崩溃；摘要会区分明确终止记录和普通异常线索。截断的堆栈无法凭空补全。
已有日志无需重新解析归档：`python application_exceptions.py --input "路径\app-all.log"`，也可对 `app-default.log` 单独提取。

页面已更名为“历史日志与崩溃”。“查看最近 ___ 小时”可自行输入，默认 24；支持 `1`、`6`、`48` 或 `0.5`（30 分钟）。
时长同时用于设备导出、缓存查询和崩溃报告。处理中锁定时长，停止或完成后可修改。
已有归档的结束时间仍以其 `export.json` 为准（没有则以当前时间为准）；只能查询该归档本身保存的时间范围，填写更长时长不能补回归档缺少的日志。
命令行对应参数：`history_tool.py export ... --hours 6` 或 `history_tool.py parse ... --hours 0.5`。

关闭旧窗口，重新双击 `start_gui.vbs`，进入“24小时历史日志”页（页面标题为“游戏日志与崩溃诊断”）。

1. 在顶部选择设备，点击“读取设备应用”。
2. 搜索游戏名称，点击游戏行勾选；列表显示应用名称、真实进程名和 Bundle ID，不必手动输入进程。
3. 只查崩溃：点击“下载所选应用崩溃报告”，直接保存近24小时的原始报告和 `.summary.txt` 摘要，不需要解析历史归档。
4. 同时查看游戏运行日志：点击“导出24小时并解析所选应用”。先下载相关崩溃报告，然后导出设备归档并只输出所选游戏的日志。
5. 已有归档：点击“选择归档并列出应用”。首次建立索引后，勾选归档中实际出现的应用，点击“从当前归档提取所选应用”。之后可以换选其他应用，直接使用索引。

当前解析器第一次处理新归档仍需扫描全部二进制记录，但改用精简 CSV，避免 JSON 消息参数大幅膨胀。
处理中可点击“停止解析”，停止后台导出/解析进程及索引查询。未完成的索引和 CSV 中间文件会清理，已有完整缓存保留。
已生成的部分输出保留，并写入 `CANCELLED.txt` 标记，不应当作完整结果；再次运行会使用新的输出目录。
扫描结果保存在 `cache/history/*.sqlite` 的压缩索引中；相同归档后续不再解析，按进程、应用目录及时间查询，并按时间排序输出。
缓存会占磁盘空间，可在没有任务运行时手动清理 `cache/history`；清理后下次需重建。归档改动会自动产生新缓存键。

默认只生成 `appname-应用名/app-all.log`、`app-error.log`、`app-info.log` 等和 `summary.json`，不重复生成总日志、系统日志和大型 JSONL。
导出并解析的文本位于输出目录 `parsed/`；崩溃报告位于 `crashes/appname-应用名/`。
崩溃摘要包括异常类型、终止原因、应用补充信息及崩溃线程前20个栈帧。未符号化地址仍可能需要对应版本 dSYM。
JetsamEvent 为内存压力报告；报告出现游戏进程名并不代表该游戏被终止，需要查看报告的 reason 等字段。
ERROR/FAULT 日志用于排查线索，不等同于崩溃原因；未发现报告或日志也不能证明游戏没崩溃。
设备换了需重新读取应用列表。进程名称相同的应用会结合 `.app` 目录匹配，降低混入其他应用日志的风险。

下面的命令行“全部日志”功能保留用于高级排查；带 `--app` 时同样使用所选应用和缓存模式，不再生成全部系统日志。

## 最近24小时历史日志：Windows 导出及解析

重新打开窗口，进入“24小时历史日志”页：

1. 在窗口顶部选择设备。
2. 填写应用进程名，可输入多个：`Dominoes,Jigsawdeck`，也可使用显示名称映射：`多米诺=Dominoes`。
3. 点击“导出设备24小时日志并解析”。设备保存的历史日志先下载为归档，再在 Windows 上解析。
4. 完成后点击“打开输出文件夹”，使用记事本或 Notepad++ 查看 `.log` 文本。

也可以点击“解析已有 .logarchive”，不用再连接设备。
输出存放在 `exports/history24h-时间/`；导出并解析的文本位于其 `parsed/` 子目录：

```text
all.log                 所选24小时的总日志
all.jsonl               同一批日志的结构化JSONL
system.log              系统进程的日志
unknown.log             进程路径不足、无法确定分类的日志
appname-Dominoes/
    app-all.log         应用全部级别
    app-error.log       ERROR + FAULT
    app-fault.log       FAULT
    app-info.log        INFO
    app-debug.log       DEBUG
    app-default.log     DEFAULT
summary.json            时间范围、日志数量、各应用计数、实际最早/最晚时间
parser-diagnostics.txt  解析器警告和错误
```

其他应用会按其进程名自动拆分；指定应用没找到也会创建空文件。系统分类依据进程路径，不按消息中是否出现 Apple 字样判断。
系统进程目录包含 `/System/`、`/usr/`、`/bin/`、`/sbin/`；应用依据 `.app/` 路径或你明确输入的进程名识别。
24小时窗口以开始导出的电脑时间为终点，最终解析再次严格筛选时间。离线解析新归档优先使用旁边的 `export.json` 的原始窗口，其他归档默认以当前时间为终点。
时间显示为北京时间。设备应开启自动时间；设备未保存的日志、已清理记录和被隐私遮蔽的字段无法还原。文件顺序跟随解析器，不保证全局按时间排列。

PowerShell 命令：

```powershell
.\.venv\Scripts\python.exe history_tool.py export --udid 设备UDID --app Dominoes --app Jigsawdeck
.\.venv\Scripts\python.exe history_tool.py parse "logs\history-xxx.logarchive" --app Dominoes
# 指定离线解析窗口的结束时间
.\.venv\Scripts\python.exe history_tool.py parse "logs\history-xxx.logarchive" --end "2026-11-27T12:00:00+08:00" --app Dominoes
```

Windows 解析器来自 [Mandiant macos-UnifiedLogs](https://github.com/mandiant/macos-UnifiedLogs)，已安装 v0.7.0 并校验 SHA256。
中间 JSONL 可能很大，成功解析后自动清理；若无匹配记录则保留用于排查。
如需重新安装，运行 `setup_history_parser.ps1`。依赖授权文件位于 `tools/unifiedlogs/` 下载包解压目录中。

通过 Python 的 pymobiledevice3 读取 USB 连接的 iPhone/iPad 实时系统日志。

## 准备

1. 安装 Python 3.12 或更高版本。
2. 安装 Windows 的 Apple Devices（Apple 设备）应用或带设备驱动的 iTunes。
3. USB 连接设备，解锁手机，点击“信任此电脑”。

## 使用

双击 `start_logs.bat` 打开图形界面，首次运行会安装依赖。
安装好依赖后，双击 `start_gui.vbs` 可直接打开窗口，无黑色控制台。
界面按时间、进程、PID、级别、分类/子系统和内容分列；错误红色、信息蓝色、调试灰色。
分类来自 iOS 提供的 subsystem/category，未提供时为空，不猜测分类。
支持级别筛选、关键词搜索（输入后点击筛选或按回车）、关闭自动滚动、点击查看完整内容和导出当前筛选。
“应用进程”需填写可执行文件名；开始采集后，修改设备或应用需停止并重新开始。
界面保留最近 5000 条，全部采集日志自动存为 `logs/*.jsonl`，筛选不会影响存盘。
每次开始采集会清空 GUI 列表。设备通道返回的、时间早于本次开始采集的记录只写入文件，不显示在 GUI，也不会出现在“导出当前筛选”中。
无法解析时间的输出仍显示，以免隐藏连接诊断。无时区的设备时间按与电脑相同的当地时间比较，请保持设备和电脑时间一致。
每次开始采集还会在后台主动导出设备保存的历史系统日志至 `logs/history-*.logarchive`，不加载到 GUI。
`history-*.json` 记录导出状态、设备及归档大小，失败时也保留原因。实时日志仍在 `ios-*.jsonl`。
历史归档是 Apple 二进制日志格式，不是可直接打开的文本；可复制到 Mac 用 Console 或 `log show --archive 路径` 查看。
只能导出设备尚未清理、且实际保存过的日志，不保证包含所有应用的标准输出。
窗口顶部可下拉选择设备，显示设备名称、iOS 版本和 UDID。首次打开只有一台设备时会自动采集。
换设备：点击停止，等待采集结束，插入新设备并信任电脑，点击刷新设备，选择设备后开始采集。

## 历史崩溃报告

在“崩溃报告”页点击“读取报告列表”，可查看所选设备上已有的 .ips/.crash 等报告，包含插入电脑之前生成的报告。
按应用名或文件名筛选，双击报告查看完整内容；JSON 自动缩进。“下载选中报告”保存原始文件，不删除设备报告。
列表也可能包含内存终止和系统诊断报告，并非每份都是应用异常崩溃。刚崩溃的报告可能尚未生成，请稍后刷新。
更换设备后需重新读取列表。定位具体代码行通常需要与应用版本匹配的 dSYM。
日志默认保存在 `logs` 目录；按 Ctrl+C 停止。

PowerShell 中也可以运行：

```powershell
.\.venv\Scripts\python.exe ios_logs.py --list
.\.venv\Scripts\python.exe ios_logs.py
.\.venv\Scripts\python.exe ios_logs.py --filter Jigsaw --filter error
.\.venv\Scripts\python.exe ios_logs.py --process Jigsaw
.\.venv\Scripts\python.exe ios_logs.py --udid 设备UDID --output logs\my-ios.log
```

关键词忽略大小写，多个关键词匹配任意一个即可；保存的是过滤后的日志。
这是设备系统日志流，应用日志是否可见取决于应用的日志方式和 iOS 的日志策略。
如果看不到设备，先确认 Apple Devices 能识别手机，再检查 USB 线、解锁和信任状态。
