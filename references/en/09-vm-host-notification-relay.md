# 09 | Route B Optional Add-On: VM Guest to Windows Host Notification Relay

> **Scope & Boundary**: This playbook captures a single-machine field-tested design for forwarding **Claude Desktop completion and approval alerts from a Windows VM guest to the Windows host**. It makes **zero changes to VM network topology, the OpenWrt gateway, guest GPO firewall, or Clash proxy**, using only existing VMware Shared Folders as an atomic JSON queue.
>
> **Redaction & Portability**: This skill does not ship a second copy of runtime scripts to maintain, nor does it hardcode machine-specific VM names, usernames, or drive paths. Before reusing, confirm your own `<VM_NAME>`, `<GUEST_USER>`, `<HOST_CLAUDE_ROOT>`, `<SHARE_DIR>`, `<GUEST_TASK_NAME>`, `<HOST_AUMID>`, and Claude Desktop build. Local icons and extracted audio assets stay in your deployment directory; concrete single-machine instance details belong in local-only workspace docs.

---

## 1. Use Case & Architecture

When working in other applications on the Windows host, the user can receive real-time **response-completed** and **input/approval-needed** alerts from Claude Desktop running inside the isolated VMware guest without switching back to VMware.

```text
[Guest <VM_NAME> (<GUEST_USER>)]
  ├─ Native Toast source: read-only SQLite poll on wpndatabase.db (0.5s)
  └─ Ordinary Chat source: local read-only UIA helper ClaudeChatState.exe (250ms)
         │  (fixed completion copy only; no chat text, title, or URL exported)
         ▼  Atomic write (.tmp -> os.replace)
[VMware Shared Folder Queue] <SHARE_DIR>\dispatch\<notify-queue>\
  ├─ Notification event: vm3-notify-<id>-<stamp_ms>.json
  └─ Host focus-left signal: _host_focus_left.flag (Unix ms timestamp)
         │
         ▼  Poll (1s), display, and archive to _host_done\
[Windows Host]
  ├─ WinRT native Toast (custom AUMID: <HOST_AUMID>, no VMware switch action)
  └─ WinMM mciSendString plays locally extracted official MP3
```

**Lifecycle & Startup**:
- **Guest collector**: started at `<GUEST_USER>` logon by Windows Scheduled Task `<GUEST_TASK_NAME>` using headless `pythonw.exe` (single-instance mutex). It spawns `ClaudeChatState.exe` as a child process bound to its stdin pipe (exiting automatically when the parent closes).
- **Host watcher**: **NOT configured for host boot autostart**. Launched on demand by `Ensure-HostNotifyWatcher` inside the VM launcher via a hidden VBS wrapper (single-instance mutex).

---

## 2. Two Event Sources

### 2.1 Native Windows Toasts (Questions, Approvals, Supported Completions)

- **Read-only SQLite snapshot**: opens `%LOCALAPPDATA%\Microsoft\Windows\Notifications\wpndatabase.db` every `0.5s` via `sqlite3.connect(DB_PATH.as_uri() + "?mode=ro", uri=True)`.
- **Never skip queries by file metadata**: SQLite WAL commits may leave DB/WAL file size and `mtime` unchanged, so each poll must run the read-only query directly.
- **Composite cursor**: stores `(ArrivalTime, Id)` in `%LOCALAPPDATA%\ClaudeGuard\notify-forwarder-state.json` (migrating from legacy `last_id`), querying `WHERE (n.ArrivalTime, n.Id) > (?, ?) AND lower(h.PrimaryId) LIKE '%claude%' AND n.Type = 'toast'`. Using `ArrivalTime` prevents missed rows even if `Id` rolls back.
- **Queue JSON fields**: `id`, `arrival_time`, `app`, `title`, `body`, `ts`.

### 2.2 Ordinary Chat Completion (Local Windows UI Automation)

Ordinary Chat completions may not emit native Windows Toasts in current builds, so the local read-only helper `ClaudeChatState.exe` (compiled from `ClaudeChatState.cs` using .NET Framework 4.x `csc.exe` with `UIAutomationClient.dll` and `UIAutomationTypes.dll`) polls the UIA tree every `250ms`:

1. **On-demand Chromium accessibility**: on first seeing a `claude.exe` main window in the current session, calls `AccessibleObjectFromWindow(hwnd, 1, ...)` (`oleacc.dll`) so Chromium exposes its accessibility tree.
2. **Ordinary Chat matching**: locates `ControlType.Document` with `ValuePattern` URL matching `https://claude.ai/chat/<guid>`.
3. **Completion rule**: within the same `(hwnd, pid, chatId)` context, observes a Stop button (`Stop response`, `Stop generating`, `停止回复`, etc.) while backgrounded, then observes that button disappear and a new assistant action toolbar (`Copy` + `Retry` with a new `RuntimeId`) appear within `4s`.
4. **Keep display active during background generation**: calls `SetThreadExecutionState(ES_CONTINUOUS | ES_DISPLAY_REQUIRED)` while generating in background, then clears it.
5. **Redaction boundary**: emits fixed metadata and copy only (`id = -1`, `app = "Claude.Desktop.ChatCompletion"`, `title = "Claude"`, fixed body `"Ordinary Chat response completed."` / `"普通 Chat 已完成回复。"`), never exporting chat text, title, or conversation URL.

---

## 3. Focus Handling

Claude Desktop may suppress native Toasts if it believes it is in the foreground, and Chromium may pause UIA updates if its window is left minimized. Focus is coordinated across host and guest:

1. **Host focus-left signal**: every `1s`, the host watcher checks whether the foreground process matches `^vmware`. When focus leaves VMware for another host app, it writes a 13-digit Unix ms timestamp to `_host_focus_left.flag`.
2. **Guest check & taskbar unfocus**: the guest collector reads `_host_focus_left.flag` (13-digit ms, `< 8s` old), verifies the guest foreground window belongs to `claude.exe`, and attempts `AttachThreadInput` + `SetForegroundWindow(Shell_TrayWnd)`.
3. **Verify actual foreground (never assume success)**: immediately re-checks `GetForegroundWindow()`. Cross-process `SetForegroundWindow` can fail under Windows restrictions; failures are logged accurately.
4. **Fallback & Ordinary Chat unactivated restore**:
   - If Claude remains foreground, calls `ShowWindowAsync(hwnd, SW_MINIMIZE)` and polls `IsIconic(hwnd)`;
   - If the window is the active ordinary Chat window (`is_chat_window`), immediately calls `ShowWindowAsync(hwnd, SW_SHOWNOACTIVATE)` and verifies `!IsIconic(hwnd) && GetForegroundWindow() != hwnd` so the window stays **visible yet unactivated**, keeping Chromium rendering and UIA state active while backgrounded.

---

## 4. Host Presentation, Audio & Storage Layout

### 4.1 WinRT Native Toast & AUMID Registration

- **HKCU custom AUMID** (`<HOST_AUMID>`, e.g. `Claude.Desktop.Relay`):
  - `DisplayName` = `Claude`
  - `IconUri` = `<HOST_ICON_PATH>` (small header icon; clear `IconBackgroundColor`)
  - `ShowInActionCenter` = `1`
- **Toast XML (`ToastGeneric`)**:
  - Shows `Claude` + small icon at the top, `title` and `body` (no large/hero body image), and bottom attribution `From <VM_NAME>` (or localized equivalent);
  - Configures **no VMware launch or window-switching arguments**;
  - Sets `<audio silent="true"/>` whenever a local MP3 is played to prevent double audio (falls back to `ms-winsoundevent:Notification.Default` if the MP3 is missing).

### 4.2 Official Audio Matching & Playback

- Extract `answer_ready.mp3` and `tool_approval_needed.mp3` locally from the guest Claude Desktop client resources (e.g. `ion-dist.asar`) into your host deployment `sounds\` folder (do not commit binary/copyrighted assets into this skill repo).
- **Routing**: matches `title + " " + body` against bilingual approval/input/permission/folder-access patterns (`approval|permission|needs?.*input|waiting for (?:your )?(?:input|confirmation)|confirm|folder access request` and Chinese equivalents) to play `tool_approval_needed.mp3`; all other alerts play `answer_ready.mp3`.
- **Playback**: uses `winmm.dll` `mciSendString` (`open "<path>" type mpegvideo alias claude_sfx` → `play claude_sfx wait` → `close claude_sfx`) for reliable background PowerShell playback.

### 4.3 Queue, Archive & Log Locations

| Side | Purpose | Path Pattern |
|---|---|---|
| Shared folder | Pending JSON queue | `<SHARE_DIR>\dispatch\<notify-queue>\vm3-notify-*.json` (keep in `.gitignore`) |
| Shared folder | Host focus-left flag | `<SHARE_DIR>\dispatch\<notify-queue>\_host_focus_left.flag` |
| Shared folder | Processed archive | `<SHARE_DIR>\dispatch\<notify-queue>\_host_done\` (`.err` on parse error, `.duplicate` on duplicate) |
| Guest | Collector & UIA helper | `%LOCALAPPDATA%\ClaudeGuard\notify-forwarder.py`, `ClaudeChatState.exe` |
| Guest | Cursor & log | `%LOCALAPPDATA%\ClaudeGuard\notify-forwarder-state.json`, `notify-forwarder.log` (> 200 KB rotation) |
| Host | Watcher script & log | `<HOST_TOOLS_DIR>\Host-VM3NotifyWatcher.ps1`, `%LOCALAPPDATA%\ClaudeGuard\host-notify-watcher.log` (> 200 KB rotation) |
| Host | Launcher log | `%LOCALAPPDATA%\ClaudeGuard\Launcher\start-vm3.log` |

---

## 5. Troubleshooting, Acceptance, Boundaries & Rollback

### 5.1 Five-Stage Troubleshooting Checklist

1. **Event source**: check `wpndatabase.db` (read-only) for new `claude` + `toast` rows; verify `ClaudeChatState.exe` is running and a `https://claude.ai/chat/<guid>` document is active.
2. **Guest collector log**: inspect `%LOCALAPPDATA%\ClaudeGuard\notify-forwarder.log` for `Initialized`, focus handling lines, `Detected ordinary Chat response completion`, and `Forwarded id=...`.
3. **Shared queue & archive**: inspect `<SHARE_DIR>\dispatch\<notify-queue>\` for stuck `.json` files and `_host_done\` for archived or `.err`/`.duplicate` files.
4. **Host Toast**: run the watcher with `-Test` (`TEST_TOAST_SENT`), check `host-notify-watcher.log`, verify `HKCU:\Software\Classes\AppUserModelId\<HOST_AUMID>`, and confirm `notifier.Setting` is `Enabled`.
5. **WinMM audio log**: check `host-notify-watcher.log` for `Played Claude sound answer_ready.mp3.` / `tool_approval_needed.mp3.` or `WinMM open/play failed (code=...)`.

### 5.2 Acceptance Criteria & Single-Machine Field Sample

> **Sample Notice**: The 2026-11-29 observations below are single-machine field samples, not universal certification across all Windows or Claude Desktop builds. Re-verify end-to-end on your own machine.

- **Minimum live acceptance** must distinguish at least two event types:
  1. **Native question/approval Toast**: recorded sample (`Id=152`, `hub-awaiting`) delivered to host Toast in ~1s with `tool_approval_needed.mp3`, header `Claude` + small icon, no body image, and VM attribution footer.
  2. **Ordinary Chat completion**: recorded sample with unactivated window restore delivered fixed completion Toast in ~2s after completion with `answer_ready.mp3`.
- **Synthetic/offline checks**: 6 Chat state-machine cases (normal sequence, duplicate sample, stale reply, chat switch, foreground completion, expired state), 5 bilingual sound-matching cases, and isolated WAL tests (unchanged file metadata and `Id` rollback) passed.

### 5.3 Known Boundaries

- Monitors only the **currently visible** ordinary Chat conversation; switching chats mid-turn or replies finishing faster than the 250ms poll may miss completion detection.
- **Pending live verification (`not_run`)**: Toast click behavior and Claude Code completion Toasts were not yet live-verified in the referenced audit record.

### 5.4 Rollback

1. **Guest side**: disable/pause `<GUEST_TASK_NAME>`, restore the prior `notify-forwarder.py` from backup, and restart the task (retaining `last_id` in `notify-forwarder-state.json` prevents replay; `ClaudeChatState.exe` may stay unused on disk).
2. **Host side (if removing completely)**: stop the running host watcher PowerShell process and remove the `Ensure-HostNotifyWatcher` call from the VM launcher.
