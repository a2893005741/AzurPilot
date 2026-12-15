"""用故障日志中的回退状态验证 UU 恢复，不改动测试机的显示或服务。"""

import sys
import time
from unittest.mock import Mock, patch

import pytest

if sys.platform != 'win32':
    pytest.skip('Windows 显示恢复', allow_module_level=True)

from module.device.platform import display_guard as guard
from module.device.platform.windows_display import Display, TARGET


HEALTHY = Display('UU', TARGET, '4.6.0 / AMD Radeon 780M Graphics')
FALLBACK = Display('UU', TARGET, '1.1.0 / GDI Generic')
DETACHED = Display('', (640, 480, 0), '')


@pytest.fixture
def desktop(monkeypatch, tmp_path):
    monkeypatch.setenv('LOCALAPPDATA', str(tmp_path))
    mock = Mock()
    mock.stop.is_set.return_value = mock.stop.wait.return_value = False
    mock._standalone_guard.return_value = False
    mock._recent_timeout.return_value = time.time() - 30
    for name in ('_standalone_guard', '_recent_timeout', 'read_display', 'restart_uu', 'apply_4k', 'refresh_modes'):
        monkeypatch.setattr(guard, name, getattr(mock, name))
    return mock


def test_reconnect_then_verify_and_share_cooldown(desktop):
    attached = Display('UU', (1920, 1080, 60), '1.1.0 / GDI Generic')
    desktop.read_display.side_effect = [DETACHED, DETACHED, attached, attached, HEALTHY, FALLBACK]
    assert guard.recover_recent(desktop.stop)
    assert not guard.recover_recent(desktop.stop)
    desktop.restart_uu.assert_called_once_with()
    desktop.apply_4k.assert_called_once_with(attached)
    desktop.refresh_modes.assert_not_called()


def test_refresh_alone_restores_acceleration(desktop):
    desktop.read_display.side_effect = [FALLBACK, FALLBACK, HEALTHY]
    assert guard.recover_recent(desktop.stop)
    desktop.refresh_modes.assert_called_once_with()
    desktop.restart_uu.assert_not_called()
    desktop.apply_4k.assert_not_called()


@pytest.mark.parametrize('states', [[None], [HEALTHY], [Display('UU', (1920, 1080, 60), '')], [DETACHED, HEALTHY]])
def test_leave_other_or_recovering_desktops_untouched(desktop, states):
    desktop.read_display.side_effect = states
    assert guard.recover_recent(desktop.stop)
    desktop.restart_uu.assert_not_called()
    desktop.refresh_modes.assert_not_called()
    desktop.apply_4k.assert_not_called()


def test_standalone_task_has_priority(desktop):
    desktop._standalone_guard.return_value = True
    assert guard.recover_recent(desktop.stop)
    desktop.read_display.assert_not_called()


def test_only_amd_timeout_triggers_recovery():
    xml = ("<Event xmlns='http://schemas.microsoft.com/win/2004/08/events/event'>"
           "<System><TimeCreated SystemTime='2026-12-15T13:30:18.7217413Z'/></System>"
           "<EventData><Data>{}</Data><Data/></EventData></Event>")
    with (
        patch.object(guard.win32evtlog, 'EvtQuery'),
        patch.object(guard.win32evtlog, 'EvtNext', return_value=(1,)),
        patch.object(guard.win32evtlog, 'EvtRender', side_effect=[xml.format('nvlddmkm'), xml.format('amduw23g')]),
    ):
        assert guard._recent_timeout() is None
        assert guard._recent_timeout() == 1797341418.721741
