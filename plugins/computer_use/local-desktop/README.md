# local-desktop computer-use backend

远程大脑 + 本地执行臂：Hermes gateway 跑在服务器上，`computer_use` 的截屏与鼠标/键盘
注入通过 SSH 落到用户自己的桌面机（优先 Windows）执行。

```
桌面机（Windows） --出站 SSH / 反向隧道--> 服务器 gateway
                                              │
                        ssh <alias> powershell -Command -  （经反向隧道回连桌面机 sshd）
                                              ▼
                               scripts/local_desktop.ps1（.NET + user32）
```

## 配置

`config.yaml`（`computer_use.backend` 是选择 provider 的键）：

```yaml
computer_use:
  backend: local-desktop
  local_desktop:
    # 二选一：~/.ssh/config 别名，或 user@host
    ssh_target: pandora-desktop
    # 也可用 ssh_host / ssh_user / ssh_port / ssh_key 组合
    # ssh_port: 22
    # ssh_key: ~/.ssh/id_ed25519
    timeout: 30            # 单条 SSH 命令超时（秒）
    connect_timeout: 10    # ssh ConnectTimeout（秒）
    powershell: powershell.exe
```

- 未配置 `local_desktop.*` 时，回退到 `terminal.ssh_host` / `terminal.ssh_user` /
  `terminal.ssh_port` / `terminal.ssh_key`（与 `TERMINAL_ENV=ssh` 共用同一台桌面机时方便）。
- 也接受 `plugins.entries.local-desktop.settings.*` 作为兜底。
- **不支持密码**：配置里出现 `password` / `passwd` / `passphrase` 字段会直接报错；
  SSH 固定 `BatchMode=yes`，只走 key / ssh-agent / `~/.ssh/config` 别名。

## 反向隧道（服务器零入站端口）

1. 桌面机启用 OpenSSH Server（监听 `127.0.0.1:22` 即可），并配好免密登录服务器。
2. 桌面机建立出站反向隧道并保活（示例，开机自启）：

   ```powershell
   ssh -N -o ServerAliveInterval=15 -o ServerAliveCountMax=3 -R 2222:127.0.0.1:22 hermes@server
   ```

   服务器上 `127.0.0.1:2222` 即桌面机 sshd。
3. 服务器 `~/.ssh/config` 增加别名：

   ```
   Host pandora-desktop
       HostName 127.0.0.1
       Port 2222
       User <desktop-user>
       IdentityFile ~/.ssh/pandora_desktop
   ```

4. 服务器上验证：`ssh pandora-desktop echo ok`，再执行
   `hermes computer-use doctor`（`local-desktop` 会打印目标/ssh 客户端检查结果）。

## Windows 桌面端要求与已知限制

- 脚本使用 PowerShell 5.1+、`System.Windows.Forms` / `System.Drawing`（截屏）以及
  `user32` P/Invoke（`SetCursorPos`、`SendInput`、`EnumWindows`、`SetForegroundWindow`）。
- **必须运行在交互式桌面会话中**：Windows OpenSSH 默认把登录会话放到 Session 0，
  没有可见桌面，截屏/输入会失败（返回 `no_display` / `execution_failed`）。需要让
  sshd 或执行脚本的进程落在已登录用户的交互会话里（例如用户会话内自启的 SSH/代理进程）。
- 只截取主显示器（`GetSystemMetrics(0/1)` 物理像素，进程已调用 `SetProcessDPIAware`）。
- 没有无障碍树：`capture(mode="ax")` 返回空元素列表，`element=` 点击/拖拽/滚动与
  `set_value` 返回 `unsupported_action`；请用坐标操作。
- 键名白名单在 Python 侧校验并映射为虚拟键码；未知键/未知修饰键/越界坐标在发往桌面
  之前就被拒绝。

## 支持的动作面（对齐 `ComputerUseBackend`）

| 方法 | 状态 | 说明 |
|---|---|---|
| `capture(mode=som/vision)` | ✅ | 主屏 PNG base64；无 SOM 覆盖层/元素 |
| `capture(mode=ax)` | ✅（空） | 返回屏幕尺寸，元素为空并附说明 |
| `click` / `double_click` / `right_click` / `middle_click` | ✅ | 坐标点击，支持 `click_count`、`modifiers`、`bring_to_front`（需先 `focus_app`） |
| `drag` | ✅ | 坐标拖拽，支持 button/modifiers |
| `scroll` | ✅ | up/down/left/right，amount 1..50，可带坐标与 modifiers |
| `type_text` | ✅ | `SendInput` `KEYEVENTF_UNICODE`，`\n`/`\t` 按回车/制表符 |
| `key` | ✅ | `ctrl+shift+s` / `ctrl-alt-t` / `return` / `f5` 等 |
| `move_mouse(x, y)` | ✅ | 附加方法，指针移动（带越界校验） |
| `screen_size()` / `get_screen_size()` | ✅ | 主屏尺寸（带缓存） |
| `list_windows` / `list_apps` / `focus_app` | ✅ | `EnumWindows` 可见顶层窗口，`SetForegroundWindow` |
| `set_value` / `element=` 寻址 | ❌ | 无无障碍树，返回 `unsupported_action` |

## 错误与安全

- 坐标在 Python 侧按主屏尺寸校验：负数或 `>= width/height` 返回 `out_of_bounds`，
  非整数返回 `invalid_coordinate`；越界不会发 SSH。
- 按键组合/修饰键白名单校验：未知键返回 `invalid_key`，未知修饰键返回 `invalid_modifier`。
- SSH 超时返回 `ssh_timeout`，连接失败（`rc=255`）/ssh 缺失返回 `ssh_error`，
  远端脚本未产出结果或 JSON 损坏返回 `protocol_error`，均带可读消息。
- 执行器可注入：`LocalDesktopBackend(config=..., runner=...)`，单测用假 runner
  验证参数、解析与错误处理（本机 Linux 无 Windows 真机，真实桌面执行待 Windows 验证）。

## 测试

```bash
# stdlib（无需 pytest）
python3 -m unittest discover -s plugins/computer_use/local-desktop/tests -p 'test_*.py'

# pytest（如环境已安装）
python3 -m pytest plugins/computer_use/local-desktop/tests -q

# 插件校验
python3 -m hermes_cli.main plugins validate plugins/computer_use/local-desktop
```
