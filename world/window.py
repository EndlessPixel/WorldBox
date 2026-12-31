"""窗口位置固定与多实例布局。

Ursina 在启动时调用 center_on_screen()，多个实例会把窗口叠在同一位置；
窗口管理器还可能在创建后微调原点。这里提供显式的 --window-x/--window-y/
--window-size 参数，以及按进程槽位自动错开的兜底布局，便于双窗口联机互测。
"""

import atexit
import os
import sys
import tempfile
import time
from pathlib import Path

from ursina import Vec2, application, window

_SLOT_DIR = Path(tempfile.gettempdir()) / 'worldbox-window-slots'


def parse_window_options(argv=None):
    """解析窗口命令行参数；返回 {x, y, size, lock}。"""
    args = list(sys.argv[1:] if argv is None else argv)
    opts = {'x': None, 'y': None, 'size': None, 'lock': False}
    i = 0
    while i < len(args):
        arg = args[i]
        if arg == '--window-position' and i + 1 < len(args):
            pair = args[i + 1].replace(',', ' ').split()
            if len(pair) >= 2:
                try:
                    opts['x'], opts['y'] = int(pair[0]), int(pair[1])
                except ValueError:
                    pass
            i += 2
            continue
        if arg == '--window-size' and i + 1 < len(args):
            pair = args[i + 1].replace(',', ' ').split()
            if len(pair) >= 2:
                try:
                    opts['size'] = (int(pair[0]), int(pair[1]))
                except ValueError:
                    pass
            i += 2
            continue
        if arg in ('--window-x', '--window-y') and i + 1 < len(args):
            try:
                opts['x' if arg == '--window-x' else 'y'] = int(args[i + 1])
            except ValueError:
                pass
            i += 2
            continue
        if arg == '--lock-window-position':
            opts['lock'] = True
        i += 1
    return opts


def _pid_alive(pid):
    if pid <= 0:
        return False
    if sys.platform == 'win32':
        import ctypes
        handle = ctypes.windll.kernel32.OpenProcess(0x1000, False, pid)
        if not handle:
            return False
        ctypes.windll.kernel32.CloseHandle(handle)
        return True
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


def acquire_slot():
    """占用最小空闲实例槽位（0, 1, 2...），进程退出后自动释放。"""
    try:
        _SLOT_DIR.mkdir(parents=True, exist_ok=True)
    except OSError:
        return 0
    pid = os.getpid()
    for attempt in range(2):
        try:
            existing = list(_SLOT_DIR.iterdir())
        except OSError:
            return 0
        for item in existing:
            parts = item.name.split('.')
            if len(parts) != 2 or not parts[0].isdigit() or not parts[1].isdigit():
                continue
            if not _pid_alive(int(parts[1])):
                try:
                    item.unlink()
                except OSError:
                    pass
        used = {int(item.name.split('.')[0]) for item in _SLOT_DIR.iterdir()
                if item.name.split('.')[0].isdigit() and len(item.name.split('.')) == 2}
        slot = 0
        while slot in used:
            slot += 1
        marker = _SLOT_DIR / f'{slot}.{pid}'
        try:
            marker.write_text(str(pid), encoding='ascii')
            atexit.register(lambda p=marker: _unlink(p))
            return slot
        except OSError:
            continue
    return 0


def _unlink(path):
    try:
        path.unlink()
    except OSError:
        pass


class WindowPlacement:
    """记录目标窗口位置并在窗口被 Ursina/WM 复位时恢复。"""

    def __init__(self, x, y, lock=False):
        self.x = int(x)
        self.y = int(y)
        self.lock = bool(lock)
        self._check_timer = 0.0

    def apply(self):
        if application.window_type == 'none':
            return
        try:
            window.position = Vec2(self.x, self.y)
        except Exception:
            pass

    def enforce(self, dt, force=False):
        """周期性检查位置是否漂移；只在显式锁定时或 force 时复位。"""
        if not (self.lock or force) or application.window_type == 'none':
            return
        self._check_timer += dt
        if not force and self._check_timer < 0.5:
            return
        self._check_timer = 0.0
        try:
            pos = window.position
            if abs(pos.x - self.x) > 2 or abs(pos.y - self.y) > 2:
                self.apply()
        except Exception:
            pass


def setup_window(argv=None):
    """在 Ursina() 之后调用：返回 WindowPlacement 供每帧保持位置。"""
    opts = parse_window_options(argv)
    slot = acquire_slot()
    monitor = getattr(window, 'main_monitor', None)
    mon_x = int(monitor.x) if monitor else 0
    mon_y = int(monitor.y) if monitor else 0
    mon_w = int(monitor.width) if monitor else 1920
    mon_h = int(monitor.height) if monitor else 1080

    if opts['size']:
        try:
            window.size = Vec2(*opts['size'])
        except Exception:
            pass
    elif slot > 0:
        # 第二个及后续实例默认缩到半屏左右，避免完全遮挡第一个窗口
        try:
            window.size = Vec2(max(640, mon_w // 2 - 40),
                               max(480, mon_h - 120))
        except Exception:
            pass

    if opts['x'] is not None or opts['y'] is not None:
        try:
            cur = window.position
        except Exception:
            cur = Vec2(mon_x, mon_y)
        x = opts['x'] if opts['x'] is not None else int(cur.x)
        y = opts['y'] if opts['y'] is not None else int(cur.y)
    else:
        # 按槽位阶梯错开，保证两个未传参数的实例也能同时操作
        x = mon_x + (slot * 60) % max(1, mon_w // 2)
        y = mon_y + (slot * 48) % max(1, mon_h // 3)

    placement = WindowPlacement(x, y, lock=opts['lock'])
    placement.apply()
    # 立即同步一次 UI 相机镜头：Ursina 把 ui_lens 的 film size 放在
    # aspectRatioChanged 事件里更新，若窗口尺寸未变或事件尚未触发，film
    # size 会停留在默认的 (1, 1)，导致整个 UI 被放大 20 倍。
    try:
        window.update_aspect_ratio()
    except Exception:
        pass
    # Ursina 的 request_properties 是异步的，稍后再补一次以抵消 center_on_screen。
    # 注意：不能用 accept('aspectRatioChanged', ...)，Panda3D 会替换 Ursina
    # 已注册的 update_aspect_ratio 处理器，导致 UI 镜头永远不更新。
    if application.base is not None:
        application.base.doMethodLater(0.25, lambda _task: placement.apply(),
                                       'worldbox_window_position')
    return placement
