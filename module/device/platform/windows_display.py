"""Windows 控制台的 UU 虚拟显示器探测与模式恢复。只在 AMD 超时后调用。"""

import ctypes as ct
import os
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path

import pywintypes
import win32api
import win32com.client
import win32con
import win32ts

from module.logger import logger

UU_ADAPTER = 'GameViewer Virtual Display Adapter'
TARGET = (3840, 2160, 60)


@dataclass(frozen=True)
class Display:
    name: str
    mode: tuple[int, int, int]
    gl: str

    @property
    def degraded(self):
        return self.mode[:2] == (640, 480) or (self.mode == TARGET and self.gl.startswith('1.1'))

    @property
    def restored(self):
        return self.mode == TARGET and self.gl.startswith('4.') and 'Radeon' in self.gl


def active_console():
    return (win32ts.ProcessIdToSessionId(os.getpid()) == win32ts.WTSGetActiveConsoleSessionId()
            and not win32api.GetSystemMetrics(0x1000))  # SM_REMOTESESSION


def _opengl():
    try:
        result = subprocess.run(
            [sys.executable, '-I', str(Path(__file__).with_name('windows_gl.py'))],
            capture_output=True, timeout=12, creationflags=subprocess.CREATE_NO_WINDOW,
        )
    except subprocess.TimeoutExpired:
        logger.warning('[显示恢复] OpenGL 探测超时')
        return 'timeout'
    if result.returncode:
        logger.warning(f'[显示恢复] OpenGL 探测进程退出码：{result.returncode}')
        return 'unavailable'
    return result.stdout.decode('ascii', 'replace').strip()


def _active_devices(parent=None):
    index = 0
    while True:
        try:
            device = win32api.EnumDisplayDevices(parent, index)
        except pywintypes.error as e:
            if e.winerror == 0:  # 枚举结束
                return
            raise
        if device.StateFlags & win32con.DISPLAY_DEVICE_ATTACHED_TO_DESKTOP:
            yield device
        index += 1


def read_display(*, probe=True) -> Display | None:
    """仅返回单一 UU 屏或已确认无屏的 640×480 回退桌面；无屏时 name 为空。"""
    if not active_console():
        return None
    devices = list(_active_devices())
    if len(devices) > 1:
        return None
    device = devices[0] if devices else None
    wmi = win32com.client.GetObject('winmgmts:')
    monitors = wmi.ExecQuery("SELECT Name FROM Win32_PnPEntity WHERE PNPClass='Monitor' AND Present=True").Count
    if monitors == 0 and (win32api.GetSystemMetrics(0), win32api.GetSystemMetrics(1)) == (640, 480):
        # 无屏时 Windows 可能保留一个模拟输出。还需确认 UU 适配器仍在且没有其他活动屏。
        if device and device.DeviceString != UU_ADAPTER and list(_active_devices(device.DeviceName)):
            return None
        uu = wmi.ExecQuery("SELECT Name FROM Win32_PnPEntity WHERE PNPClass='Display' AND Present=True "
                           f"AND Name='{UU_ADAPTER}' AND ConfigManagerErrorCode=0")
        if uu.Count == 1:
            return Display('', (640, 480, 0), '')
    if monitors != 1 or not device or device.DeviceString != UU_ADAPTER:
        return None
    if len(list(_active_devices(device.DeviceName))) != 1:
        return None
    mode = win32api.EnumDisplaySettings(device.DeviceName, win32con.ENUM_CURRENT_SETTINGS)
    return Display(device.DeviceName, (mode.PelsWidth, mode.PelsHeight, mode.DisplayFrequency),
                   _opengl() if probe else '')


def refresh_modes(*, validate_only=False):
    """重枚举当前单屏路径，不切换拓扑，不写入系统显示配置数据库。"""
    user = ct.WinDLL('user32')
    paths, modes = ct.c_uint(), ct.c_uint()
    active_paths = 2  # QDC_ONLY_ACTIVE_PATHS
    result = user.GetDisplayConfigBufferSizes(active_paths, ct.byref(paths), ct.byref(modes))
    if result or not paths.value or not modes.value:
        return False
    # DISPLAYCONFIG_PATH_INFO / MODE_INFO，按 Win32 结构大小分配，不修改内容。
    path_data = ct.create_string_buffer(paths.value * 72)
    mode_data = ct.create_string_buffer(modes.value * 64)
    result = user.QueryDisplayConfig(active_paths, ct.byref(paths), path_data, ct.byref(modes), mode_data, None)
    if result or paths.value != 1:
        return False
    args = (paths, path_data, modes, mode_data)
    supplied, validate, apply, allow_changes, force_enumeration = 0x20, 0x40, 0x80, 0x400, 0x1000
    if user.SetDisplayConfig(*args, supplied | validate):
        return False
    if validate_only:
        return True
    live = read_display(probe=False)
    if not live or not live.name or not (live.degraded or live.mode == TARGET):
        return False
    return user.SetDisplayConfig(*args, supplied | apply | allow_changes | force_enumeration) == 0


def apply_4k(display, *, validate_only=False):
    """只对仍在原模式的同一 UU 输出应用已通过系统测试的 4K60。"""
    if not display.name:
        return False
    mode = win32api.EnumDisplaySettings(display.name, win32con.ENUM_CURRENT_SETTINGS)
    mode.PelsWidth, mode.PelsHeight, mode.DisplayFrequency = TARGET
    mode.Fields = win32con.DM_PELSWIDTH | win32con.DM_PELSHEIGHT | win32con.DM_DISPLAYFREQUENCY
    if win32api.ChangeDisplaySettingsEx(display.name, mode, win32con.CDS_TEST) != 0:
        return False
    if validate_only:
        return True
    live = read_display(probe=False)
    if not live or (live.name, live.mode) != (display.name, display.mode):
        return False
    return win32api.ChangeDisplaySettingsEx(display.name, mode, win32con.CDS_RESET) == 0


def restart_uu():
    """仅在无屏时重启已运行的 UU 服务，不提权，不强制停止依赖服务。"""
    live = read_display(probe=False)
    if not live or live.name:
        return False
    powershell = Path(win32api.GetSystemDirectory()) / 'WindowsPowerShell/v1.0/powershell.exe'
    script = """
    $ErrorActionPreference = 'Stop'
    $service = Get-Service -Name GameViewerService
    if ($service.Status -ne 'Running' -or !$service.CanStop -or $service.DependentServices.Count) { exit 1 }
    try {
        Restart-Service -InputObject $service
    } finally {
        # 即使重启命令中途失败，也不要将原本在运行的远程服务留在停止状态。
        $service.Refresh()
        if ($service.Status -eq 'Stopped') { $service.Start() }
    }
    $service.WaitForStatus('Running', [TimeSpan]::FromSeconds(15))
    """
    # 不使用 run(timeout=...)：超时杀掉进程可能正好中断服务的停止→启动。
    process = subprocess.Popen(
        [str(powershell), '-NoProfile', '-NonInteractive', '-Command', script],
        creationflags=subprocess.CREATE_NO_WINDOW, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
    )
    try:
        return process.wait(timeout=60) == 0
    except subprocess.TimeoutExpired:
        logger.warning('[显示恢复] UU 服务重启超时，保留后台操作以完成启动')
        return False
