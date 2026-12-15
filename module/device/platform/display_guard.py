"""按 Windows Display 4101 事件恢复 AMD + UU 远程桌面。"""

import os
import threading
import time
from contextlib import contextmanager
from datetime import datetime
from pathlib import Path
from xml.etree import ElementTree

import portalocker
import pythoncom
import pywintypes
import win32com.client
import win32event
import win32evtlog

from module.device.platform.windows_display import TARGET, apply_4k, read_display, refresh_modes, restart_uu
from module.logger import logger

EVENT_QUERY = "*[System[Provider[@Name='Display'] and EventID=4101 and TimeCreated[timediff(@SystemTime) <= 180000]]]"
COOLDOWN = 15 * 60


def _recent_timeout():
    flags = win32evtlog.EvtQueryChannelPath | win32evtlog.EvtQueryReverseDirection
    query = win32evtlog.EvtQuery('System', flags, EVENT_QUERY)
    events = win32evtlog.EvtNext(query, 1, 0)
    if not events:
        return None
    root = ElementTree.fromstring(win32evtlog.EvtRender(events[0], win32evtlog.EvtRenderEventXml))
    driver = root.findtext('{*}EventData/{*}Data', '')
    if not driver.lower().startswith('amd'):
        return None
    return datetime.fromisoformat(root.find('{*}System/{*}TimeCreated').get('SystemTime')).timestamp()


def _standalone_guard():
    # 独立版通过计划任务按事件运行，空闲时没有常驻进程。
    service = win32com.client.Dispatch('Schedule.Service')
    service.Connect()
    try:
        task = service.GetFolder('\\').GetTask('AzurDisplayGuard')
    except pywintypes.com_error as e:
        if e.hresult == -2147024894 or (e.excepinfo and e.excepinfo[-1] == -2147024894):  # 文件不存在
            return False
        raise
    return task.Enabled or task.State == 4  # TASK_STATE_RUNNING


def _restore(display, stop):
    if not display.name:
        logger.warning('[显示恢复] 无显示器且桌面退回 640×480，尝试重启 UU 远程服务')
        if not restart_uu():
            logger.warning('[显示恢复] 未确认 UU 重启完成，请检查虚拟屏和服务管理权限')
            return False
        for _ in range(15):
            if stop.wait(2):
                return False
            display = read_display(probe=False)
            if display and display.name:
                break
        else:
            logger.warning('[显示恢复] UU 虚拟屏未接入，请手动连接 UU 远程')
            return False
        display = read_display()
    else:
        if not refresh_modes():
            logger.warning('[显示恢复] 显示模式枚举失败，复查桌面后再尝试 4K')
        if stop.wait(3):
            return False
        display = read_display()
        if display and display.mode != TARGET and not display.degraded:
            logger.info(f'[显示恢复] 保留已改变的桌面模式：{display}')
            return True

    if not display or not display.name or stop.is_set():
        return False
    if not display.restored:
        if not apply_4k(display):
            logger.warning('[显示恢复] 4K 60Hz 模式校验或应用失败')
            return False
        for _ in range(3):
            if stop.wait(4):
                return False
            display = read_display()
            if display and display.restored:
                break
    if display and display.restored:
        logger.info(f'[显示恢复] 已确认硬件加速恢复：{display}')
        return True
    logger.warning(f'[显示恢复] 未确认恢复，请在 UU 远程中重新选择 4K：{display}')
    return False


def _recover(event_time, stop):
    if _standalone_guard():
        logger.info('[显示恢复] 独立计划任务 AzurDisplayGuard 已接管，跳过内置恢复')
        return True
    # 同一桌面的不同实例、不同安装目录共享互斥锁和冷却时间。
    directory = Path(os.environ['LOCALAPPDATA']) / 'AzurPilot'
    directory.mkdir(exist_ok=True)
    stamp = directory / 'display-recovery.stamp'
    with portalocker.Lock(directory / 'display-recovery.lock', timeout=150):
        age = time.time() - event_time
        if not 0 <= age <= 180 or stop.is_set():
            return True
        if stamp.exists() and time.time() - stamp.stat().st_mtime < COOLDOWN:
            logger.info('[显示恢复] 15 分钟冷却中，仅复查桌面状态')
            display = read_display()
            return not display or not display.degraded
        logger.info('[显示恢复] 检测到 AMD 驱动超时，等待系统自行恢复')
        if stop.wait(max(0, 20 - age)):
            return True
        display = read_display()
        if not display or not display.degraded:
            logger.info(f'[显示恢复] 无需操作：{display or "非目标桌面"}')
            return True
        if stop.wait(8):
            return True
        confirmed = read_display()
        if confirmed != display or stop.is_set():
            logger.info('[显示恢复] 桌面状态改变或监护已停止，跳过操作')
            return True
        logger.attr('显示恢复-故障状态', confirmed)
        stamp.touch()
        return _restore(confirmed, stop)


def recover_recent(stop=None):
    """供监听线程和模拟器启动前共用；本轮恢复失败时暂缓启动。"""
    try:
        event_time = _recent_timeout()
        if event_time is None:
            return True
        pythoncom.CoInitialize()
        try:
            return _recover(event_time, stop or threading.Event())
        finally:
            pythoncom.CoUninitialize()
    except portalocker.exceptions.LockException:
        logger.warning('[显示恢复] 其他实例仍在恢复，暂缓本次模拟器启动')
        return False
    except (pywintypes.error, pywintypes.com_error, OSError) as e:
        logger.warning(f'[显示恢复] Windows 检查失败，沿用模拟器原有启动流程：{e}')
        return True


def _listen(cancel, stop):
    try:
        signal = win32event.CreateEvent(None, False, False, None)
        subscription = win32evtlog.EvtSubscribe('System', win32evtlog.EvtSubscribeToFutureEvents,
                                                SignalEvent=signal, Query=EVENT_QUERY)
        logger.info('[显示恢复] 开始监听 Windows 显卡超时事件')
        # 先订阅，再补查启动前 3 分钟，避免漏掉脚本重启期间的超时。
        recover_recent(stop)
        while win32event.WaitForMultipleObjects((cancel, signal), False, win32event.INFINITE) == 1:
            while win32evtlog.EvtNext(subscription, 16, 0):
                recover_recent(stop)
    except pywintypes.error as e:
        logger.warning(f'[显示恢复] 无法监听 Windows 事件，保留模拟器启动前检查：{e}')


@contextmanager
def watch_display():
    """仅在调度器运行期间订阅事件，不安装系统任务或常驻服务。"""
    stop = threading.Event()
    cancel = win32event.CreateEvent(None, True, False, None)
    thread = threading.Thread(target=_listen, args=(cancel, stop), daemon=True, name='uu-display-guard')
    thread.start()
    try:
        yield
    finally:
        stop.set()
        win32event.SetEvent(cancel)
        thread.join(timeout=2)
