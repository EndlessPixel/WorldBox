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

import ctypes
import os
import sys
import time

from ursina import Vec2, application, mouse, window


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


_patched = False


def patch_ursina_window_properties():
    """修正 Ursina 在改鼠标锁/光标显隐时把整个共享 window 属性重发一遍的问题。

    Ursina 原生实现是 window.set_mouse_mode(...) + base.win.requestProperties(window)，
    而共享的 window 对象里留着启动时 center_on_screen 写入的旧 origin 与旧 size，
    导致玩家拖动窗口后一锁/解锁鼠标（进游戏、开菜单、切窗口焦点）就被拉回旧位置。
    这里全部改为只携带单一目标字段的全新 WindowProperties。
    """
    global _patched
    if _patched:
        return
    from panda3d.core import WindowProperties

    def _apply(props):
        base = application.base
        if application.window_type == 'none' or base is None or not base.win:
            return
        base.win.requestProperties(props)

    def locked_getter(self):
        return getattr(self, '_locked', False)

    def locked_setter(self, value):
        value = bool(value)
        self._locked = value
        props = WindowProperties()
        props.set_mouse_mode(window.M_confined if value else window.M_absolute)
        props.set_cursor_hidden(value)
        _apply(props)
        self._locked_mouse_last_frame = True

    def visible_getter(self):
        return getattr(self, '_visible', True)

    def visible_setter(self, value):
        self._visible = bool(value)
        props = WindowProperties()
        props.set_cursor_hidden(not bool(value))
        _apply(props)

    mouse_cls = type(mouse)
    mouse_cls.locked = property(locked_getter, locked_setter)
    mouse_cls.visible = property(visible_getter, visible_setter)

    win_cls = type(window)
    pos_desc = win_cls.position
    win_cls.position = property(
        pos_desc.fget,
        lambda self, value: _request_properties(origin=value))
    size_desc = win_cls.size
    win_cls.size = property(
        size_desc.fget,
        lambda self, value: value and _request_properties(size=value))
    _patched = True


_x11_state = {'lib': None, 'dpy': None, 'tried': False, 'xid': None,
              'cache_t': 0.0, 'cache_val': True}


def _x11_conn():
    if _x11_state['tried']:
        return _x11_state['lib'], _x11_state['dpy']
    _x11_state['tried'] = True
    if not sys.platform.startswith('linux') or not os.environ.get('DISPLAY'):
        return None, None
    try:
        lib = ctypes.cdll.LoadLibrary('libX11.so.6')
        lib.XOpenDisplay.argtypes = [ctypes.c_char_p]
        lib.XOpenDisplay.restype = ctypes.c_void_p
        lib.XGetInputFocus.argtypes = [ctypes.c_void_p, ctypes.POINTER(ctypes.c_ulong),
                                      ctypes.POINTER(ctypes.c_int)]
        lib.XQueryTree.argtypes = [
            ctypes.c_void_p, ctypes.c_ulong,
            ctypes.POINTER(ctypes.c_ulong), ctypes.POINTER(ctypes.c_ulong),
            ctypes.POINTER(ctypes.POINTER(ctypes.c_ulong)),
            ctypes.POINTER(ctypes.c_uint)]
        lib.XFree.argtypes = [ctypes.c_void_p]
        dpy = lib.XOpenDisplay(None)
        if not dpy:
            return None, None
        _x11_state['lib'] = lib
        _x11_state['dpy'] = dpy
    except Exception:
        return None, None
    return lib, dpy


def _own_xid():
    if _x11_state['xid']:
        return _x11_state['xid']
    base = application.base
    if base is None or not base.win:
        return 0
    try:
        _x11_state['xid'] = int(base.win.get_window_handle().get_int_handle())
    except Exception:
        _x11_state['xid'] = 0
    return _x11_state['xid']


def is_window_focused(panda_window=None):
    """当前窗口是否拥有真实键盘焦点（X11 下按焦点窗口树判断，不看 is_active）。

    Panda3D 的 is_active() 对所有已映射窗口恒为 True，同机开两个游戏时两边都会
    误判自己有焦点，同时锁鼠标并响应全局物理按键。
    """
    lib, dpy = _x11_conn()
    if lib is None or dpy is None or application.window_type == 'none':
        base = application.base
        if base is not None and base.win is not None and hasattr(base.win, 'is_active'):
            return bool(base.win.is_active())
        return True
    xid = _own_xid()
    focus = ctypes.c_ulong()
    revert = ctypes.c_int()
    lib.XGetInputFocus(dpy, ctypes.byref(focus), ctypes.byref(revert))
    cur = int(focus.value or 0)
    result = False
    if xid and cur > 1:     # 0 = None, 1 = PointerRoot
        for _ in range(32):
            if cur == xid:
                result = True
                break
            root = ctypes.c_ulong()
            parent = ctypes.c_ulong()
            children = ctypes.POINTER(ctypes.c_ulong)()
            count = ctypes.c_uint()
            ok = lib.XQueryTree(dpy, ctypes.c_ulong(cur), ctypes.byref(root),
                                ctypes.byref(parent), ctypes.byref(children),
                                ctypes.byref(count))
            if children:
                lib.XFree(ctypes.cast(children, ctypes.c_void_p))
            if not ok or int(parent.value) <= 1 or int(parent.value) == cur:
                break
            cur = int(parent.value)
    _x11_state['cache_val'] = result
    return result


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
    """在 Ursina() 之后调用：修补属性重发副作用，仅应用显式传入的窗口参数。"""
    patch_ursina_window_properties()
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
