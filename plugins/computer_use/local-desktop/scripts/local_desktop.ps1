# Hermes local-desktop executor (Windows PowerShell 5.1+).
#
# Reads one base64-encoded JSON request (substituted by backend.py at
# __REQUEST_B64__), performs screen capture or input injection with .NET
# (System.Windows.Forms / System.Drawing) and user32 P/Invoke, and prints a
# single line prefixed with HERMES_LOCAL_DESKTOP_JSON: to stdout.
#
# This file is shipped with the plugin and executed over SSH stdin:
#   ssh ... target powershell -NoProfile -NonInteractive -ExecutionPolicy Bypass -Command -
$ErrorActionPreference = 'Stop'
$utf8 = New-Object System.Text.UTF8Encoding($false)
[Console]::OutputEncoding = $utf8
$OutputEncoding = $utf8

Add-Type -AssemblyName System.Windows.Forms
Add-Type -AssemblyName System.Drawing

Add-Type -TypeDefinition @"
using System;
using System.Collections.Generic;
using System.Diagnostics;
using System.Runtime.InteropServices;
using System.Text;

public static class HermesNative
{
    [StructLayout(LayoutKind.Sequential)]
    public struct POINT { public int X; public int Y; }

    [StructLayout(LayoutKind.Sequential)]
    public struct RECT { public int Left; public int Top; public int Right; public int Bottom; }

    [StructLayout(LayoutKind.Sequential)]
    struct MOUSEINPUT
    {
        public int dx;
        public int dy;
        public uint mouseData;
        public uint dwFlags;
        public uint time;
        public IntPtr dwExtraInfo;
    }

    [StructLayout(LayoutKind.Sequential)]
    struct KEYBDINPUT
    {
        public ushort wVk;
        public ushort wScan;
        public uint dwFlags;
        public uint time;
        public IntPtr dwExtraInfo;
    }

    [StructLayout(LayoutKind.Explicit)]
    struct INPUTUNION
    {
        [FieldOffset(0)] public MOUSEINPUT mi;
        [FieldOffset(0)] public KEYBDINPUT ki;
    }

    [StructLayout(LayoutKind.Sequential)]
    struct INPUT
    {
        public uint type;
        public INPUTUNION u;
    }

    [DllImport("user32.dll", SetLastError = true)]
    static extern uint SendInput(uint nInputs, INPUT[] pInputs, int cbSize);

    [DllImport("user32.dll", SetLastError = true)]
    static extern bool SetCursorPos(int X, int Y);

    [DllImport("user32.dll")]
    static extern int GetSystemMetrics(int nIndex);

    [DllImport("user32.dll")]
    static extern bool SetProcessDPIAware();

    [DllImport("user32.dll")]
    static extern bool SetForegroundWindow(IntPtr hWnd);

    [DllImport("user32.dll")]
    static extern bool ShowWindow(IntPtr hWnd, int nCmdShow);

    [DllImport("user32.dll")]
    static extern bool IsWindowVisible(IntPtr hWnd);

    [DllImport("user32.dll")]
    static extern bool GetWindowRect(IntPtr hWnd, out RECT lpRect);

    [DllImport("user32.dll", CharSet = CharSet.Unicode)]
    static extern int GetWindowText(IntPtr hWnd, StringBuilder lpString, int nMaxCount);

    [DllImport("user32.dll")]
    static extern uint GetWindowThreadProcessId(IntPtr hWnd, out uint lpdwProcessId);

    [DllImport("user32.dll")]
    static extern IntPtr GetForegroundWindow();

    delegate bool EnumWindowsProc(IntPtr hWnd, IntPtr lParam);

    [DllImport("user32.dll")]
    static extern bool EnumWindows(EnumWindowsProc lpEnumFunc, IntPtr lParam);

    const uint INPUT_MOUSE = 0;
    const uint INPUT_KEYBOARD = 1;
    const uint KEYEVENTF_KEYUP = 0x0002;
    const uint KEYEVENTF_UNICODE = 0x0004;
    const uint MOUSEEVENTF_LEFTDOWN = 0x0002;
    const uint MOUSEEVENTF_LEFTUP = 0x0004;
    const uint MOUSEEVENTF_RIGHTDOWN = 0x0008;
    const uint MOUSEEVENTF_RIGHTUP = 0x0010;
    const uint MOUSEEVENTF_MIDDLEDOWN = 0x0020;
    const uint MOUSEEVENTF_MIDDLEUP = 0x0040;
    const uint MOUSEEVENTF_WHEEL = 0x0800;
    const uint MOUSEEVENTF_HWHEEL = 0x01000;

    static void Send(INPUT inp)
    {
        INPUT[] a = new INPUT[1];
        a[0] = inp;
        if (SendInput(1, a, Marshal.SizeOf(typeof(INPUT))) != 1)
        {
            throw new Exception("SendInput failed (Win32 error " + Marshal.GetLastWin32Error() + ")");
        }
    }

    public static void EnableDpiAwareness()
    {
        try { SetProcessDPIAware(); } catch { }
    }

    public static int ScreenWidth() { return GetSystemMetrics(0); }
    public static int ScreenHeight() { return GetSystemMetrics(1); }
    public static int VirtualLeft() { return GetSystemMetrics(76); }
    public static int VirtualTop() { return GetSystemMetrics(77); }
    public static int VirtualWidth() { return GetSystemMetrics(78); }
    public static int VirtualHeight() { return GetSystemMetrics(79); }

    public static void MoveMouse(int x, int y)
    {
        if (!SetCursorPos(x, y))
        {
            throw new Exception("SetCursorPos failed (Win32 error " + Marshal.GetLastWin32Error() + ")");
        }
    }

    public static void MouseButton(string button, bool down)
    {
        uint flag;
        switch ((button ?? "left").ToLowerInvariant())
        {
            case "left": flag = down ? MOUSEEVENTF_LEFTDOWN : MOUSEEVENTF_LEFTUP; break;
            case "right": flag = down ? MOUSEEVENTF_RIGHTDOWN : MOUSEEVENTF_RIGHTUP; break;
            case "middle": flag = down ? MOUSEEVENTF_MIDDLEDOWN : MOUSEEVENTF_MIDDLEUP; break;
            default: throw new Exception("unknown mouse button: " + button);
        }
        INPUT inp = new INPUT();
        inp.type = INPUT_MOUSE;
        inp.u.mi.dwFlags = flag;
        Send(inp);
    }

    public static void MouseWheel(int delta, bool horizontal)
    {
        INPUT inp = new INPUT();
        inp.type = INPUT_MOUSE;
        inp.u.mi.mouseData = unchecked((uint)delta);
        inp.u.mi.dwFlags = horizontal ? MOUSEEVENTF_HWHEEL : MOUSEEVENTF_WHEEL;
        Send(inp);
    }

    public static void KeyDown(int vk)
    {
        INPUT inp = new INPUT();
        inp.type = INPUT_KEYBOARD;
        inp.u.ki.wVk = (ushort)vk;
        Send(inp);
    }

    public static void KeyUp(int vk)
    {
        INPUT inp = new INPUT();
        inp.type = INPUT_KEYBOARD;
        inp.u.ki.wVk = (ushort)vk;
        inp.u.ki.dwFlags = KEYEVENTF_KEYUP;
        Send(inp);
    }

    public static void UnicodeChar(int codeUnit)
    {
        INPUT down = new INPUT();
        down.type = INPUT_KEYBOARD;
        down.u.ki.wScan = (ushort)codeUnit;
        down.u.ki.dwFlags = KEYEVENTF_UNICODE;
        Send(down);
        INPUT up = down;
        up.u.ki.dwFlags = KEYEVENTF_UNICODE | KEYEVENTF_KEYUP;
        Send(up);
    }

    public static long ForegroundWindow() { return GetForegroundWindow().ToInt64(); }

    public static bool FocusWindow(long hwnd, bool restore)
    {
        IntPtr h = new IntPtr(hwnd);
        if (restore)
        {
            ShowWindow(h, 9); // SW_RESTORE
        }
        return SetForegroundWindow(h);
    }

    public static string[] ListWindows()
    {
        List<string> rows = new List<string>();
        int z = 0;
        EnumWindows((hWnd, lParam) =>
        {
            if (!IsWindowVisible(hWnd)) return true;
            StringBuilder sb = new StringBuilder(512);
            GetWindowText(hWnd, sb, sb.Capacity);
            string title = sb.ToString();
            if (title.Length == 0) return true;
            uint pid = 0;
            GetWindowThreadProcessId(hWnd, out pid);
            if (pid == 0) return true;
            RECT r;
            GetWindowRect(hWnd, out r);
            string app = "";
            try { app = Process.GetProcessById((int)pid).ProcessName; } catch { }
            string escTitle = title.Replace("\\", "\\\\").Replace("\"", "\\\"").Replace("\r", " ").Replace("\n", " ");
            string escApp = app.Replace("\\", "\\\\").Replace("\"", "\\\"");
            bool onScreen = (r.Right > r.Left && r.Bottom > r.Top);
            rows.Add("{\"window_id\":" + hWnd.ToInt64()
                + ",\"pid\":" + pid
                + ",\"title\":\"" + escTitle + "\""
                + ",\"app_name\":\"" + escApp + "\""
                + ",\"bounds\":[" + r.Left + "," + r.Top + "," + (r.Right - r.Left) + "," + (r.Bottom - r.Top) + "]"
                + ",\"z_index\":" + (1000000 - z)
                + ",\"is_on_screen\":" + (onScreen ? "true" : "false") + "}");
            z++;
            return true;
        }, IntPtr.Zero);
        return rows.ToArray();
    }
}
"@

function Emit-Json($obj) {
    $json = $obj | ConvertTo-Json -Compress -Depth 6
    [Console]::Out.WriteLine('HERMES_LOCAL_DESKTOP_JSON:' + $json)
}

function Get-IntList($raw) {
    $list = New-Object System.Collections.Generic.List[int]
    foreach ($v in @($raw)) {
        if ($null -ne $v) { $list.Add([int]$v) }
    }
    return $list
}

$req = [System.Text.Encoding]::UTF8.GetString([System.Convert]::FromBase64String('__REQUEST_B64__')) | ConvertFrom-Json

try {
    [HermesNative]::EnableDpiAwareness()
    $action = [string]$req.action

    switch ($action) {
        'screen_size' {
            $w = [HermesNative]::ScreenWidth()
            $h = [HermesNative]::ScreenHeight()
            Emit-Json @{
                ok = $true
                width = $w
                height = $h
                virtual_x = [HermesNative]::VirtualLeft()
                virtual_y = [HermesNative]::VirtualTop()
                virtual_width = [HermesNative]::VirtualWidth()
                virtual_height = [HermesNative]::VirtualHeight()
            }
        }
        'screenshot' {
            $w = [HermesNative]::ScreenWidth()
            $h = [HermesNative]::ScreenHeight()
            if ($w -le 0 -or $h -le 0) { throw "screen has no dimensions ($w x $h); no interactive desktop session?" }
            $bmp = New-Object System.Drawing.Bitmap $w, $h
            try {
                $g = [System.Drawing.Graphics]::FromImage($bmp)
                try {
                    $g.CopyFromScreen(0, 0, 0, 0, (New-Object System.Drawing.Size $w, $h), [System.Drawing.CopyPixelOperation]::SourceCopy)
                } finally {
                    $g.Dispose()
                }
                $ms = New-Object System.IO.MemoryStream
                try {
                    $bmp.Save($ms, [System.Drawing.Imaging.ImageFormat]::Png)
                    $b64 = [System.Convert]::ToBase64String($ms.ToArray())
                } finally {
                    $ms.Dispose()
                }
            } finally {
                $bmp.Dispose()
            }
            Emit-Json @{ ok = $true; width = $w; height = $h; png_b64 = $b64 }
        }
        'mouse_move' {
            $x = [int]$req.x
            $y = [int]$req.y
            [HermesNative]::MoveMouse($x, $y)
            Emit-Json @{ ok = $true; x = $x; y = $y }
        }
        'mouse_click' {
            $x = [int]$req.x
            $y = [int]$req.y
            $button = [string]$req.button
            $count = [int]$req.click_count
            $mods = Get-IntList $req.modifier_vks
            foreach ($m in $mods) { [HermesNative]::KeyDown($m) }
            try {
                [HermesNative]::MoveMouse($x, $y)
                for ($i = 0; $i -lt $count; $i++) {
                    [HermesNative]::MouseButton($button, $true)
                    Start-Sleep -Milliseconds 25
                    [HermesNative]::MouseButton($button, $false)
                    if ($i -lt ($count - 1)) { Start-Sleep -Milliseconds 60 }
                }
            } finally {
                for ($i = $mods.Count - 1; $i -ge 0; $i--) { [HermesNative]::KeyUp($mods[$i]) }
            }
            Emit-Json @{ ok = $true; x = $x; y = $y; button = $button; click_count = $count }
        }
        'mouse_drag' {
            $fx = [int]$req.from_x
            $fy = [int]$req.from_y
            $tx = [int]$req.to_x
            $ty = [int]$req.to_y
            $button = [string]$req.button
            $steps = 12
            $mods = Get-IntList $req.modifier_vks
            foreach ($m in $mods) { [HermesNative]::KeyDown($m) }
            try {
                [HermesNative]::MoveMouse($fx, $fy)
                Start-Sleep -Milliseconds 20
                [HermesNative]::MouseButton($button, $true)
                try {
                    for ($i = 1; $i -le $steps; $i++) {
                        $nx = [int][Math]::Round($fx + (($tx - $fx) * $i / $steps))
                        $ny = [int][Math]::Round($fy + (($ty - $fy) * $i / $steps))
                        [HermesNative]::MoveMouse($nx, $ny)
                        Start-Sleep -Milliseconds 15
                    }
                } finally {
                    [HermesNative]::MouseButton($button, $false)
                }
            } finally {
                for ($i = $mods.Count - 1; $i -ge 0; $i--) { [HermesNative]::KeyUp($mods[$i]) }
            }
            Emit-Json @{ ok = $true; from_x = $fx; from_y = $fy; to_x = $tx; to_y = $ty; button = $button }
        }
        'mouse_scroll' {
            $dir = ([string]$req.direction).ToLowerInvariant()
            $amount = [int]$req.amount
            if ($amount -lt 1) { $amount = 1 }
            if ($amount -gt 50) { $amount = 50 }
            $mods = Get-IntList $req.modifier_vks
            foreach ($m in $mods) { [HermesNative]::KeyDown($m) }
            try {
                if ($null -ne $req.x -and $null -ne $req.y) {
                    [HermesNative]::MoveMouse([int]$req.x, [int]$req.y)
                }
                $delta = 120 * $amount
                switch ($dir) {
                    'up'    { [HermesNative]::MouseWheel($delta, $false) }
                    'down'  { [HermesNative]::MouseWheel(-$delta, $false) }
                    'left'  { [HermesNative]::MouseWheel($delta, $true) }
                    'right' { [HermesNative]::MouseWheel(-$delta, $true) }
                    default { throw "unknown scroll direction: $dir" }
                }
            } finally {
                for ($i = $mods.Count - 1; $i -ge 0; $i--) { [HermesNative]::KeyUp($mods[$i]) }
            }
            Emit-Json @{ ok = $true; direction = $dir; amount = $amount }
        }
        'type_text' {
            $text = [string]$req.text
            $typed = 0
            foreach ($ch in $text.ToCharArray()) {
                $code = [int][char]$ch
                if ($code -eq 13) { continue }
                if ($code -eq 10) {
                    [HermesNative]::KeyDown(13)
                    Start-Sleep -Milliseconds 10
                    [HermesNative]::KeyUp(13)
                } elseif ($code -eq 9) {
                    [HermesNative]::KeyDown(9)
                    Start-Sleep -Milliseconds 10
                    [HermesNative]::KeyUp(9)
                } else {
                    [HermesNative]::UnicodeChar($code)
                }
                $typed++
            }
            Emit-Json @{ ok = $true; typed_chars = $typed }
        }
        'key' {
            $mods = Get-IntList $req.modifier_vks
            $keyVk = [int]$req.key_vk
            foreach ($m in $mods) { [HermesNative]::KeyDown($m) }
            try {
                Start-Sleep -Milliseconds 10
                [HermesNative]::KeyDown($keyVk)
                Start-Sleep -Milliseconds 15
                [HermesNative]::KeyUp($keyVk)
            } finally {
                for ($i = $mods.Count - 1; $i -ge 0; $i--) { [HermesNative]::KeyUp($mods[$i]) }
            }
            Emit-Json @{ ok = $true; key_vk = $keyVk }
        }
        'list_windows' {
            $rows = [HermesNative]::ListWindows()
            $body = ($rows -join ',')
            [Console]::Out.WriteLine('HERMES_LOCAL_DESKTOP_JSON:{"ok":true,"windows":[' + $body + ']}')
        }
        'focus_window' {
            $hwnd = [long]$req.window_id
            $restore = [bool]$req.raise_window
            $ok = [HermesNative]::FocusWindow($hwnd, $restore)
            if (-not $ok) {
                Emit-Json @{ ok = $false; code = 'focus_failed'; error = "SetForegroundWindow failed for window $hwnd" }
            } else {
                Emit-Json @{ ok = $true; window_id = $hwnd }
            }
        }
        default {
            Emit-Json @{ ok = $false; code = 'unknown_action'; error = "unknown action: $action" }
        }
    }
} catch {
    Emit-Json @{ ok = $false; code = 'execution_failed'; error = $_.Exception.Message }
}
