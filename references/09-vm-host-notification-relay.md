# 09｜路线 B 可选扩展：VM 来宾 → Windows 宿主机通知转发

> **定位与边界**：本手册沉淀自路线 B 单机已验证的 **VM 来宾 Claude Desktop → Windows 宿主机原生通知转发** 方案。全程**不改动 VM 网络拓扑、OpenWrt 网关、GPO 防火墙或 Clash 代理**，跨机仅通过现有 VMware 共享目录传输脱敏 JSON 事件。
>
> **脱敏与可复用约定**：本 Skill 不自带第二套需要同步维护的运行脚本，也不绑定具体机器的 VM 名、用户名或盘符；复用时请先确认本机的 `<VM_NAME>`、`<GUEST_USER>`、`<HOST_CLAUDE_ROOT>`、`<SHARE_DIR>`、`<GUEST_TASK_NAME>`、`<HOST_AUMID>` 与 Claude Desktop 版本。真实部署路径、图标与音效资产保留在本机部署目录，本机实例对照见工作区参考文档。

---

## 1. 适用场景与整体架构

用户在 Windows 宿主机使用其他应用时，无需频繁切回 VMware 窗口，即可实时收到来宾内 Claude Desktop 的**回复完成**或**需要用户回答/审批**提醒。

```text
[来宾 <VM_NAME> (<GUEST_USER>)]
  ├─ 原生 Toast 源：只读轮询 Windows 通知库 wpndatabase.db（0.5s）
  └─ 普通 Chat 源：本地只读 UIA 辅助程序 ClaudeChatState.exe（250ms）
         │  （固定完成文案，不导出正文/标题/会话 URL）
         ▼  原子写入 (.tmp -> os.replace)
[VMware 共享目录队列] <SHARE_DIR>\dispatch\<notify-queue>\
  ├─ 正向事件：vm3-notify-<id>-<stamp_ms>.json
  └─ 宿主机失焦信号：_host_focus_left.flag（Unix 毫秒时间戳）
         │
         ▼  轮询（1s）并消费归档至 _host_done\
[Windows 宿主机]
  ├─ WinRT 原生 Toast（自定义 AUMID：<HOST_AUMID>，无切窗动作）
  └─ WinMM mciSendString 播放本地提取的原版 MP3
```

**生命周期与启动方式**：
- **来宾采集器**：由 Windows 计划任务 `<GUEST_TASK_NAME>` 在 `<GUEST_USER>` 登录时以 `pythonw.exe` 无黑框常驻启动（单实例互斥锁），并拉起同目录 `ClaudeChatState.exe`（通过 stdin 管道绑定父进程，父进程退出即自动退出）。
- **宿主机监听器**：**不设宿主机开机自启**，由 VM 启动器内的 `Ensure-HostNotifyWatcher` 在拉起或检查到 VM 运行时通过隐藏 VBS 包装器按需静默拉起（单实例互斥锁）。

---

## 2. 两类事件的来源与采集规则

### 2.1 原生 Windows Toast（提问、审批、部分完成通知）

- **只读采集**：使用 `sqlite3.connect(DB_PATH.as_uri() + "?mode=ro", uri=True)` 每 `0.5s` 打开只读快照查询 `%LOCALAPPDATA%\Microsoft\Windows\Notifications\wpndatabase.db`。
- **禁止用文件签名跳过查询**：SQLite WAL 提交可能不更新主库或 WAL 文件大小/`mtime`，因此每次轮询必须直接执行只读 SQL 查询，不得依赖文件大小或修改时间缓存跳过。
- **双字段游标**：游标保存为 `(ArrivalTime, Id)`（写入 `%LOCALAPPDATA%\ClaudeGuard\notify-forwarder-state.json`，兼容从旧版 `last_id` 迁移），条件为 `WHERE (n.ArrivalTime, n.Id) > (?, ?) AND lower(h.PrimaryId) LIKE '%claude%' AND n.Type = 'toast'`。即使通知库 `Id` 发生回退，仍能凭 `ArrivalTime` 防止漏报。
- **队列 JSON 字段**：`id`、`arrival_time`、`app`、`title`、`body`、`ts`。

### 2.2 普通 Chat 回复完成（本地 Windows UI Automation）

普通 Chat 回复完成在某些版本下不写入系统原生 Toast，因此由来宾本地辅助程序 `ClaudeChatState.exe`（由 `ClaudeChatState.cs` 经 Windows .NET Framework 4.x `csc.exe` 编译，引用同框架 WPF 目录下的 `UIAutomationClient.dll` 与 `UIAutomationTypes.dll`）每 `250ms` 轮询当前会话界面状态：

1. **按需激活无障碍树**：首次发现当前桌面会话中的 `claude.exe` 主窗口时，通过 `oleacc.dll` 的 `AccessibleObjectFromWindow(hwnd, 1, ...)` 请求 Chromium 暴露本地无障碍树。
2. **定位普通 Chat 文档**：查找 `ControlType.Document` 且 `ValuePattern` URL 为 `https://claude.ai/chat/<guid>` 的页面。
3. **完成判定依据**：在同一 `(hwnd, pid, chatId)` 上下文内，先观测到“停止回复”类按钮（如 `停止回复`、`停止响应`、`停止生成`、`Stop response`、`Stop generating`），随后在后台生成期间该按钮消失，并在 `4s` 窗口内出现新的助手回复操作栏（同时包含 `Copy` 与 `Retry` 按钮且工具栏 `RuntimeId` 不同于生成前）。
4. **防休眠/保持渲染**：后台生成期间调用 `SetThreadExecutionState(ES_CONTINUOUS | ES_DISPLAY_REQUIRED)` 短暂保持来宾显示活动，结束后恢复。
5. **脱敏边界**：普通 Chat 完成事件只写入固定元数据与固定文案（`id = -1`、`app = "Claude.Desktop.ChatCompletion"`、`title = "Claude"`、`body = "普通 Chat 已完成回复。"`），**绝不携带聊天正文、会话标题或会话 URL**。

---

## 3. 焦点处理与窗口状态控制

Claude Desktop 在以为自己处于前台时可能抑制系统通知，且 Chromium 在窗口完全最小化后可能停止刷新普通 Chat UIA 状态，因此必须协同处理宿主机与来宾焦点：

1. **宿主机发出失焦信号**：宿主机监听器每秒检查前台窗口所属进程是否匹配 `^vmware`。当焦点从 VMware 切到其他宿主机应用时，向队列目录写入 `_host_focus_left.flag`（13 位 Unix 毫秒时间戳）。
2. **来宾校验与尝试切焦点**：来宾采集器读取 `_host_focus_left.flag`（校验为 13 位数字且距当前时间 `< 8s`），确认来宾实际前台窗口属于 `claude.exe` 后，通过 `AttachThreadInput` + `SetForegroundWindow(Shell_TrayWnd)` 尝试把焦点移至任务栏。
3. **必须校验实际前台（禁止把尝试当成功）**：调用 `SetForegroundWindow` 后必须再次 `GetForegroundWindow()` 核对；跨进程前台激活受 Windows 限制可能失败，失败时绝不伪造“已失焦”日志。
4. **失败回退与普通 Chat 特殊恢复**：
   - 若前景仍停留在原 Claude 窗口，调用 `ShowWindowAsync(hwnd, SW_MINIMIZE)` 并轮询 `IsIconic(hwnd)`；
   - 若该窗口正是当前普通 Chat 窗口（`is_chat_window`），最小化确认后再立即调用 `ShowWindowAsync(hwnd, SW_SHOWNOACTIVATE)` 并校验 `!IsIconic(hwnd) && GetForegroundWindow() != hwnd`——使窗口**保持可见但未激活**，既让 Claude 处于后台状态，又保证界面与 UIA 控件树继续刷新。

---

## 4. 宿主机展示、音效与落盘位置

### 4.1 WinRT 原生 Toast 与 AUMID 注册

- **HKCU 自定义 AUMID**（如 `<HOST_AUMID>` = `Claude.Desktop.Relay`）：
  - `DisplayName` = `Claude`
  - `IconUri` = `<HOST_ICON_PATH>`（本地部署的 Claude 小图标，显示在通知顶部；清除 `IconBackgroundColor`）
  - `ShowInActionCenter` = `1`
- **Toast XML 规范（`ToastGeneric`）**：
  - 顶部显示 `Claude` + 小图标，正文为 `title` 与 `body`（**正文无大图标/Hero 图**），底部归属文字固定为 `<text placement="attribution">来自 <VM_NAME></text>`；
  - **不配置启动参数或 VMware 切窗动作**，避免误触抢占宿主机当前工作焦点；
  - 当命中本地 MP3 时设置 `<audio silent="true"/>` 防止系统提示音与 MP3 双响；本地 MP3 缺失时回退 `ms-winsoundevent:Notification.Default`。

### 4.2 原版音效匹配与播放

- 从来宾 Claude Desktop 客户端资源（如 `ion-dist.asar`）本地提取 `answer_ready.mp3` 与 `tool_approval_needed.mp3`，存放在宿主机本地部署目录的 `sounds\` 下（不纳入本开源 Skill 仓库）。
- **匹配规则**：对 `title + " " + body` 做中英文正则匹配，命中待输入/确认/批准/权限/文件夹访问请求（如 `需要(?:您|你)?(?:提供信息|输入|确认|批准|授权)`、`approval|permission|needs?.*input|waiting for (?:your )?(?:input|confirmation)|confirm|folder access request`）播放 `tool_approval_needed.mp3`，其余播放 `answer_ready.mp3`。
- **播放实现**：宿主机监听器通过 `winmm.dll` 的 `mciSendString` 同步执行 `open "<path>" type mpegvideo alias claude_sfx` → `play claude_sfx wait` → `close claude_sfx`，确保后台 PowerShell 进程稳定出声。

### 4.3 队列、归档与日志位置

| 侧 | 用途 | 路径约定（`<...>` 替换为本机实际路径） |
|---|---|---|
| 共享目录 | 待消费事件队列 | `<SHARE_DIR>\dispatch\<notify-queue>\vm3-notify-*.json`（建议加入 `.gitignore`） |
| 共享目录 | 宿主机失焦标志 | `<SHARE_DIR>\dispatch\<notify-queue>\_host_focus_left.flag` |
| 共享目录 | 已消费归档 | `<SHARE_DIR>\dispatch\<notify-queue>\_host_done\`（解析失败后缀 `.err`，重复后缀 `.duplicate`） |
| 来宾 | 采集器脚本与辅助程序 | `%LOCALAPPDATA%\ClaudeGuard\notify-forwarder.py`、`ClaudeChatState.exe` |
| 来宾 | 游标与运行日志 | `%LOCALAPPDATA%\ClaudeGuard\notify-forwarder-state.json`、`notify-forwarder.log`（> 200 KB 自动轮转） |
| 宿主机 | 监听器脚本与日志 | `<HOST_TOOLS_DIR>\Host-VM3NotifyWatcher.ps1`、`%LOCALAPPDATA%\ClaudeGuard\host-notify-watcher.log`（> 200 KB 自动轮转） |
| 宿主机 | 启动器日志 | `%LOCALAPPDATA%\ClaudeGuard\Launcher\start-vm3.log` |

---

## 5. 逐段排查、验收基线、已知边界与回滚

### 5.1 五段逐段排查清单

1. **事件源**：
   - 原生 Toast：在来宾只读查询 `wpndatabase.db` 中 `Notification` 与 `NotificationHandler` 是否新增 `claude` + `toast` 行；
   - 普通 Chat：确认 `ClaudeChatState.exe` 进程存在，且前端存在 `https://claude.ai/chat/<guid>` 文档。
2. **来宾采集日志**：检查 `%LOCALAPPDATA%\ClaudeGuard\notify-forwarder.log` 是否记录 `Initialized`、`Guest focus left Claude` / `Guest Chat window restored without activating Claude`、`Detected ordinary Chat response completion` 与 `Forwarded id=...`。
3. **共享队列与归档**：检查 `<SHARE_DIR>\dispatch\<notify-queue>\` 是否有滞留 `.json`，以及 `_host_done\` 中是否已归档或出现 `.err` / `.duplicate`。
4. **宿主机 Toast**：在宿主机执行监听脚本的 `-Test` 参数（如 `Host-VM3NotifyWatcher.ps1 -Test`）验证 `TEST_TOAST_SENT`，并检查 `host-notify-watcher.log`、`HKCU:\Software\Classes\AppUserModelId\<HOST_AUMID>` 与 Windows 通知开关（`notifier.Setting` 需为 `Enabled`）。
5. **WinMM 播放日志**：在 `host-notify-watcher.log` 核对是否出现 `Played Claude sound answer_ready.mp3.` / `tool_approval_needed.mp3.`，或 `WinMM open/play failed (code=...)`。

### 5.2 真实验收要求与单机实测参考

> **样本声明**：以下记录为作者单机部署实例在 2026-11-29 的真机与单元实测样本，不构成对所有 Windows 版本或 Claude Desktop 版本的通用认证；其他环境启用前须按 5.1 逐段实测。

- **真实验收至少区分两类事件**：
  1. **需要用户回答/审批的原生 Toast**：实测 `Id=152`（`hub-awaiting`）写入来宾通知库后约 `1s` 宿主机完成 Toast 提交并播放 `tool_approval_needed.mp3`，顶部显示 `Claude` + 小图标、正文无大图、底部为来源标识。
  2. **普通 Chat 回复完成**：实测来宾无激活恢复窗口保持可见后，普通 Chat 完成后约 `2s` 在宿主机弹出 `普通 Chat 已完成回复。` Toast 并播放 `answer_ready.mp3`。
- **离线/合成回归记录**：6 个普通 Chat 状态转移用例（真实序列、重复样本、旧回复、切换会话、前台结束、过期状态）、5 个中英文音效正则用例、以及独立 WAL 测试库的“文件签名未变新记录”和“`Id` 回退防漏报”测试均通过。

### 5.3 已知边界

- **仅监测当前可见普通 Chat 会话**：生成期间切换至其他会话，或回复过快导致 250ms 轮询未能捕获“停止回复”按钮时，普通 Chat 完成提醒可能漏报。
- **尚待真机补验项**：Toast **点击行为**与 **Claude Code 完成通知**在所引审计记录中尚待真机实测（`not_run`）。

### 5.4 安全回滚步骤

1. **停用并恢复来宾采集端**：在来宾暂停或禁用 `<GUEST_TASK_NAME>`，从备份目录恢复旧版 `notify-forwarder.py` 后重启该计划任务（保留 `notify-forwarder-state.json` 中的 `last_id` 可避免历史通知重放；`ClaudeChatState.exe` 可留在原地，旧脚本不会调用它）。
2. **停止并移除宿主机监听端（如需彻底回滚）**：终止宿主机运行中的通知监听 PowerShell 进程，从备份恢复宿主机脚本或移除 VM 启动器中的 `Ensure-HostNotifyWatcher` 调用。
