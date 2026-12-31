"""窗口位置/尺寸辅助。

默认绝不主动移动或缩放窗口：窗口的初始位置与大小完全交给 Ursina / 窗口
管理器，玩家拖拽调整后的结果也不会被程序覆盖。只有显式传入命令行参数时才
会调整窗口：

    --window-x / --window-y / --window-position x,y   设置窗口位置
    --window-size w,h                                  设置窗口大小
    --lock-window-position                             锁定位置（玩家仍可自由缩放）

所有对窗口的修改都通过全新的 Panda3D WindowProperties 只请求原点或尺寸，
不携带旧值，避免像 window.position = ... 那样把旧尺寸一并重新应用，
导致玩家刚调整好的窗口大小被改回去。
"""

import sys

from ursina import Vec2, application, window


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


def _request_properties(origin=None, size=None):
    """只请求给定的原点/尺寸，不携带其它窗口属性（尤其是旧尺寸）。"""
    if application.window_type == 'none':
        return False
    base = application.base
    if base is None or not getattr(base, 'win', None):
        return False
    try:
        from panda3d.core import WindowProperties
        props = WindowProperties()
        if origin is not None:
            props.setOrigin(int(origin[0]), int(origin[1]))
        if size is not None:
            props.setSize(int(size[0]), int(size[1]))
        base.win.requestProperties(props)
        return True
    except Exception:
        return False


class WindowPlacement:
    """显式指定的窗口位置（以及可选的锁定）。默认什么都不做。"""

    def __init__(self, x=None, y=None, lock=False):
        self.x = int(x) if x is not None else None
        self.y = int(y) if y is not None else None
        self.lock = bool(lock)
        self._check_timer = 0.0
        # 显式指定位置时，窗口刚创建可能还没映射完成，Ursina 的
        # center_on_screen 请求会在之后生效；于是延后一次（仅在窗口就绪后）
        # 应用用户明确要求的位置。默认无参数时 active=False，完全不干预。
        self._startup_pending = self.x is not None and self.y is not None
        self._startup_timer = 0.0
        self._startup_delay = 0.15

    @property
    def active(self):
        return self.x is not None and self.y is not None

    def apply(self):
        """把窗口原点移动到目标位置；不触碰窗口尺寸。"""
        if not self.active:
            return
        _request_properties(origin=(self.x, self.y))

    def enforce(self, dt, force=False):
        """应用显式位置；仅在显式锁定时周期检查漂移。绝不修改尺寸。"""
        if not self.active or application.window_type == 'none':
            return
        if self._startup_pending:
            self._startup_timer += dt
            if not force and self._startup_timer < self._startup_delay:
                return
            self._startup_pending = False
            self._check_timer = 0.0
            self.apply()
            if not self.lock:
                return
        if not self.lock:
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
    """在 Ursina() 之后调用：仅应用显式传入的窗口参数，返回 WindowPlacement。"""
    opts = parse_window_options(argv)

    if opts['size']:
        try:
            _request_properties(size=opts['size'])
        except Exception:
            pass

    x = opts['x']
    y = opts['y']
    if x is not None or y is not None:
        try:
            cur = window.position
        except Exception:
            cur = Vec2(0, 0)
        x = x if x is not None else int(cur.x)
        y = y if y is not None else int(cur.y)
        placement = WindowPlacement(x, y, lock=opts['lock'])
    elif opts['lock']:
        # 只传了 --lock-window-position：锁定当前窗口位置
        try:
            cur = window.position
            placement = WindowPlacement(int(cur.x), int(cur.y), lock=True)
        except Exception:
            placement = WindowPlacement(lock=False)
    else:
        # 默认完全不干预窗口位置与尺寸
        placement = WindowPlacement(lock=False)

    # 立即同步一次 UI 相机镜头：Ursina 把 ui_lens 的 film size 放在
    # aspectRatioChanged 事件里更新，若窗口尺寸未变或事件尚未触发，film
    # size 会停留在默认的 (1, 1)，导致整个 UI 被放大 20 倍。
    try:
        window.update_aspect_ratio()
    except Exception:
        pass
    return placement
