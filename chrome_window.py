# -*- coding: utf-8 -*-
"""Keep the dedicated Chrome reachable without raising it over the user's work.

Background runs used to launch with ``--window-position=-2400,0``. After that
window was minimized, Windows restored it to the same off-screen origin, so a
taskbar click looked like the browser ignored the click. Restore bounds now
stay on a visible monitor. A minimized window is not restored or focused.

Win32 ``SetWindowPlacement`` can rewrite ``rcNormalPosition`` while the window
stays minimized. CDP cannot: ``Browser.setWindowBounds`` rejects left/top
while ``windowState`` is minimized, and restoring first would flash the window.
"""
from __future__ import annotations

import json
import os
from dataclasses import dataclass
from typing import Callable, Iterable

SW_SHOWMINIMIZED = 2
SW_SHOWNOACTIVATE = 4
SW_SHOWMINNOACTIVE = 7
GW_OWNER = 4
MONITORINFOF_PRIMARY = 1
MIN_VISIBLE_W = 80
MIN_VISIBLE_H = 32
DEFAULT_WIDTH = 1440
DEFAULT_HEIGHT = 900
DEFAULT_OFFSET = (80, 40)


@dataclass(frozen=True)
class Rect:
    left: int
    top: int
    right: int
    bottom: int

    @property
    def width(self) -> int:
        return int(self.right) - int(self.left)

    @property
    def height(self) -> int:
        return int(self.bottom) - int(self.top)

    def moved_to(self, left: int, top: int) -> "Rect":
        return Rect(int(left), int(top), int(left) + self.width, int(top) + self.height)


@dataclass(frozen=True)
class Monitor:
    bounds: Rect
    work: Rect
    primary: bool = False


@dataclass
class WindowState:
    window_id: object
    restore: Rect
    minimized: bool
    source: str = "win32"


def rect_from_bounds(left, top, width, height) -> Rect:
    left, top = int(left), int(top)
    return Rect(left, top, left + int(width), top + int(height))


def intersection(a: Rect, b: Rect) -> Rect | None:
    left = max(a.left, b.left)
    top = max(a.top, b.top)
    right = min(a.right, b.right)
    bottom = min(a.bottom, b.bottom)
    if right <= left or bottom <= top:
        return None
    return Rect(left, top, right, bottom)


def restore_visible_on_monitors(
    rect: Rect,
    monitors: Iterable[Monitor],
    *,
    min_w: int = MIN_VISIBLE_W,
    min_h: int = MIN_VISIBLE_H,
) -> bool:
    """True when enough of the restore rect sits on some monitor to grab it."""
    for monitor in monitors:
        hit = intersection(rect, monitor.bounds)
        if hit is not None and hit.width >= min_w and hit.height >= min_h:
            return True
    return False


def primary_monitor(monitors: list[Monitor]) -> Monitor | None:
    if not monitors:
        return None
    for monitor in monitors:
        if monitor.primary:
            return monitor
    return monitors[0]


def fallback_monitors() -> list[Monitor]:
    screen = Rect(0, 0, 1920, 1080)
    work = Rect(0, 0, 1920, 1040)
    return [Monitor(bounds=screen, work=work, primary=True)]


def default_restore_rect(
    monitors: list[Monitor] | None = None,
    *,
    width: int = DEFAULT_WIDTH,
    height: int = DEFAULT_HEIGHT,
    offset: tuple[int, int] = DEFAULT_OFFSET,
) -> Rect:
    """Place the restore rect on the primary work area, including a left-side primary."""
    monitors = list(monitors or []) or fallback_monitors()
    monitor = primary_monitor(monitors) or fallback_monitors()[0]
    work = monitor.work
    width = min(int(width), max(320, work.width - 40))
    height = min(int(height), max(240, work.height - 40))
    left = work.left + int(offset[0])
    top = work.top + int(offset[1])
    if left + width > work.right:
        left = max(work.left, work.right - width)
    if top + height > work.bottom:
        top = max(work.top, work.bottom - height)
    if left < work.left:
        left = work.left
    if top < work.top:
        top = work.top
    return Rect(left, top, left + width, top + height)


def workspace_to_screen(rect: Rect, primary_work: Rect) -> Rect:
    """WINDOWPLACEMENT uses workspace coords whose origin is the primary work area."""
    return Rect(
        rect.left + primary_work.left,
        rect.top + primary_work.top,
        rect.right + primary_work.left,
        rect.bottom + primary_work.top,
    )


def screen_to_workspace(rect: Rect, primary_work: Rect) -> Rect:
    return Rect(
        rect.left - primary_work.left,
        rect.top - primary_work.top,
        rect.right - primary_work.left,
        rect.bottom - primary_work.top,
    )


def plan_window_update(
    window: WindowState,
    monitors: list[Monitor],
    *,
    park: bool = False,
    show: bool = False,
) -> dict | None:
    """Decide how to update one window. None means leave it alone.

    park: background launch — keep minimized, restore bounds on-screen, no focus.
    show: interactive login launch — restore onto a visible monitor, still no
    forced focus here (login.bring_onscreen raises it afterwards).
    otherwise: reuse — only rescue restore bounds that sit off every monitor.
    """
    monitors = list(monitors or []) or fallback_monitors()
    reachable = restore_visible_on_monitors(window.restore, monitors)
    target = window.restore if reachable else default_restore_rect(
        monitors, width=max(window.restore.width, 320), height=max(window.restore.height, 240),
    )
    if show:
        if reachable and not window.minimized:
            return None
        return {
            "restore": target if not reachable else window.restore,
            "minimized": False,
            "activate": False,
        }
    if park:
        return {
            "restore": target,
            "minimized": True,
            "activate": False,
        }
    if reachable:
        return None
    # Unreachable: put restore bounds on-screen. If the window is currently
    # shown off-screen, minimize it so the correction does not pop it forward.
    return {
        "restore": target,
        "minimized": True,
        "activate": False,
    }


class FakeBackend:
    """In-memory backend for unit tests."""

    def __init__(self, monitors: list[Monitor], windows: list[WindowState]):
        self._monitors = list(monitors)
        self.windows = list(windows)
        self.applied: list[dict] = []
        self.focused = False

    def monitors(self) -> list[Monitor]:
        return list(self._monitors)

    def list_windows(self) -> list[WindowState]:
        return list(self.windows)

    def apply(self, window: WindowState, restore: Rect, minimized: bool, activate: bool) -> bool:
        self.applied.append({
            "window_id": window.window_id,
            "restore": restore,
            "minimized": bool(minimized),
            "activate": bool(activate),
            "source": window.source,
        })
        if activate:
            self.focused = True
        for item in self.windows:
            if item.window_id == window.window_id:
                item.restore = restore
                item.minimized = bool(minimized)
        return True


def _win32_available() -> bool:
    return os.name == "nt"


def list_monitors() -> list[Monitor]:
    if not _win32_available():
        return fallback_monitors()
    try:
        found = _enum_monitors()
    except Exception:
        found = []
    return found or fallback_monitors()


def _enum_monitors() -> list[Monitor]:
    import ctypes
    from ctypes import wintypes

    class RECT(ctypes.Structure):
        _fields_ = [
            ("left", wintypes.LONG), ("top", wintypes.LONG),
            ("right", wintypes.LONG), ("bottom", wintypes.LONG),
        ]

    class MONITORINFO(ctypes.Structure):
        _fields_ = [
            ("cbSize", wintypes.DWORD),
            ("rcMonitor", RECT),
            ("rcWork", RECT),
            ("dwFlags", wintypes.DWORD),
        ]

    monitors: list[Monitor] = []
    user32 = ctypes.windll.user32
    MonitorEnumProc = ctypes.WINFUNCTYPE(
        wintypes.BOOL, wintypes.HMONITOR, wintypes.HDC, ctypes.POINTER(RECT), wintypes.LPARAM,
    )

    def _callback(hmonitor, _hdc, _lprect, _lparam):
        info = MONITORINFO()
        info.cbSize = ctypes.sizeof(MONITORINFO)
        if not user32.GetMonitorInfoW(hmonitor, ctypes.byref(info)):
            return True
        bounds = Rect(info.rcMonitor.left, info.rcMonitor.top, info.rcMonitor.right, info.rcMonitor.bottom)
        work = Rect(info.rcWork.left, info.rcWork.top, info.rcWork.right, info.rcWork.bottom)
        monitors.append(Monitor(
            bounds=bounds, work=work, primary=bool(info.dwFlags & MONITORINFOF_PRIMARY),
        ))
        return True

    cb = MonitorEnumProc(_callback)
    user32.EnumDisplayMonitors(0, 0, cb, 0)
    return monitors


def _primary_work(monitors: list[Monitor]) -> Rect:
    monitor = primary_monitor(monitors) or fallback_monitors()[0]
    return monitor.work


class Win32Backend:
    def __init__(self, pids: Iterable[int] | None = None, monitors: list[Monitor] | None = None):
        self.pids = {int(pid) for pid in (pids or []) if int(pid) > 0}
        self._monitors = monitors

    def monitors(self) -> list[Monitor]:
        if self._monitors is not None:
            return list(self._monitors)
        return list_monitors()

    def list_windows(self) -> list[WindowState]:
        if not _win32_available() or not self.pids:
            return []
        try:
            return _win32_list_windows(self.pids, self.monitors())
        except Exception:
            return []

    def apply(self, window: WindowState, restore: Rect, minimized: bool, activate: bool) -> bool:
        if window.source != "win32" or not _win32_available():
            return False
        try:
            return _win32_apply(int(window.window_id), restore, minimized, activate, self.monitors())
        except Exception:
            return False


def _win32_list_windows(pids: set[int], monitors: list[Monitor]) -> list[WindowState]:
    import ctypes
    from ctypes import wintypes

    class RECT(ctypes.Structure):
        _fields_ = [
            ("left", wintypes.LONG), ("top", wintypes.LONG),
            ("right", wintypes.LONG), ("bottom", wintypes.LONG),
        ]

    class POINT(ctypes.Structure):
        _fields_ = [("x", wintypes.LONG), ("y", wintypes.LONG)]

    class WINDOWPLACEMENT(ctypes.Structure):
        _fields_ = [
            ("length", wintypes.UINT),
            ("flags", wintypes.UINT),
            ("showCmd", wintypes.UINT),
            ("ptMinPosition", POINT),
            ("ptMaxPosition", POINT),
            ("rcNormalPosition", RECT),
        ]

    user32 = ctypes.windll.user32
    found: list[WindowState] = []
    work = _primary_work(monitors)
    WndEnumProc = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)

    def _callback(hwnd, _lparam):
        pid = wintypes.DWORD()
        user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
        if pid.value not in pids:
            return True
        if user32.GetWindow(hwnd, GW_OWNER):
            return True
        name = ctypes.create_unicode_buffer(256)
        user32.GetClassNameW(hwnd, name, 256)
        if not str(name.value).startswith("Chrome_WidgetWin_"):
            return True
        iconic = bool(user32.IsIconic(hwnd))
        if not iconic and not user32.IsWindowVisible(hwnd):
            return True
        place = WINDOWPLACEMENT()
        place.length = ctypes.sizeof(WINDOWPLACEMENT)
        if not user32.GetWindowPlacement(hwnd, ctypes.byref(place)):
            return True
        raw = Rect(
            place.rcNormalPosition.left, place.rcNormalPosition.top,
            place.rcNormalPosition.right, place.rcNormalPosition.bottom,
        )
        restore = workspace_to_screen(raw, work)
        minimized = iconic or int(place.showCmd) in (SW_SHOWMINIMIZED, SW_SHOWMINNOACTIVE)
        found.append(WindowState(window_id=int(hwnd), restore=restore, minimized=minimized, source="win32"))
        return True

    cb = WndEnumProc(_callback)
    user32.EnumWindows(cb, 0)
    return found


def _win32_apply(hwnd: int, restore: Rect, minimized: bool, activate: bool, monitors: list[Monitor]) -> bool:
    import ctypes
    from ctypes import wintypes

    class RECT(ctypes.Structure):
        _fields_ = [
            ("left", wintypes.LONG), ("top", wintypes.LONG),
            ("right", wintypes.LONG), ("bottom", wintypes.LONG),
        ]

    class POINT(ctypes.Structure):
        _fields_ = [("x", wintypes.LONG), ("y", wintypes.LONG)]

    class WINDOWPLACEMENT(ctypes.Structure):
        _fields_ = [
            ("length", wintypes.UINT),
            ("flags", wintypes.UINT),
            ("showCmd", wintypes.UINT),
            ("ptMinPosition", POINT),
            ("ptMaxPosition", POINT),
            ("rcNormalPosition", RECT),
        ]

    user32 = ctypes.windll.user32
    place = WINDOWPLACEMENT()
    place.length = ctypes.sizeof(WINDOWPLACEMENT)
    if not user32.GetWindowPlacement(hwnd, ctypes.byref(place)):
        return False
    work = _primary_work(monitors)
    local = screen_to_workspace(restore, work)
    place.rcNormalPosition.left = int(local.left)
    place.rcNormalPosition.top = int(local.top)
    place.rcNormalPosition.right = int(local.right)
    place.rcNormalPosition.bottom = int(local.bottom)
    if minimized:
        place.showCmd = SW_SHOWMINNOACTIVE
    elif activate:
        place.showCmd = 1  # SW_SHOWNORMAL
    else:
        place.showCmd = SW_SHOWNOACTIVATE
    place.flags = 0
    if not user32.SetWindowPlacement(hwnd, ctypes.byref(place)):
        return False
    if activate:
        user32.SetForegroundWindow(hwnd)
    return True


def _cdp_call(ws, msg_id: int, method: str, params: dict | None = None, timeout: float = 4.0):
    ws.send(json.dumps({"id": msg_id, "method": method, "params": params or {}}))
    deadline_reads = 20
    for _ in range(deadline_reads):
        raw = ws.recv()
        data = json.loads(raw)
        if data.get("id") == msg_id:
            if data.get("error"):
                raise RuntimeError(str(data["error"]))
            return data.get("result") or {}
    raise TimeoutError(method)


class CdpBackend:
    def __init__(
        self,
        debug_info: dict | None = None,
        monitors: list[Monitor] | None = None,
        connect: Callable | None = None,
    ):
        self.debug_info = debug_info or {}
        self._monitors = monitors
        self._connect = connect

    def monitors(self) -> list[Monitor]:
        if self._monitors is not None:
            return list(self._monitors)
        return list_monitors()

    def _open(self):
        ws_url = str(self.debug_info.get("webSocketDebuggerUrl") or "")
        if not ws_url:
            return None
        if self._connect is not None:
            return self._connect(ws_url)
        from websocket import create_connection

        return create_connection(ws_url, timeout=4, suppress_origin=True)

    def list_windows(self) -> list[WindowState]:
        ws = None
        try:
            ws = self._open()
            if ws is None:
                return []
            targets = (_cdp_call(ws, 1, "Target.getTargets").get("targetInfos") or [])
            windows: list[WindowState] = []
            seen: set[int] = set()
            msg_id = 2
            for target in targets:
                if str(target.get("type") or "") != "page":
                    continue
                target_id = target.get("targetId")
                if not target_id:
                    continue
                info = _cdp_call(ws, msg_id, "Browser.getWindowForTarget", {"targetId": target_id})
                msg_id += 1
                window_id = int(info.get("windowId"))
                if window_id in seen:
                    continue
                seen.add(window_id)
                bounds = info.get("bounds") or {}
                if not bounds:
                    got = _cdp_call(ws, msg_id, "Browser.getWindowBounds", {"windowId": window_id})
                    msg_id += 1
                    bounds = got.get("bounds") or {}
                restore = rect_from_bounds(
                    bounds.get("left") or 0,
                    bounds.get("top") or 0,
                    bounds.get("width") or DEFAULT_WIDTH,
                    bounds.get("height") or DEFAULT_HEIGHT,
                )
                state = str(bounds.get("windowState") or "normal")
                windows.append(WindowState(
                    window_id=window_id,
                    restore=restore,
                    minimized=state == "minimized",
                    source="cdp",
                ))
            return windows
        except Exception:
            return []
        finally:
            if ws is not None:
                try:
                    ws.close()
                except Exception:
                    pass

    def apply(self, window: WindowState, restore: Rect, minimized: bool, activate: bool) -> bool:
        if window.source != "cdp":
            return False
        # CDP cannot move a minimized window without restoring it first.
        if window.minimized:
            return False
        ws = None
        try:
            ws = self._open()
            if ws is None:
                return False
            msg_id = 1
            if (restore.left, restore.top, restore.width, restore.height) != (
                window.restore.left, window.restore.top, window.restore.width, window.restore.height
            ):
                _cdp_call(ws, msg_id, "Browser.setWindowBounds", {
                    "windowId": int(window.window_id),
                    "bounds": {
                        "left": int(restore.left),
                        "top": int(restore.top),
                        "width": int(restore.width),
                        "height": int(restore.height),
                        "windowState": "normal",
                    },
                })
                msg_id += 1
            if minimized:
                _cdp_call(ws, msg_id, "Browser.setWindowBounds", {
                    "windowId": int(window.window_id),
                    "bounds": {"windowState": "minimized"},
                })
            elif not window.minimized and activate:
                _cdp_call(ws, msg_id, "Browser.setWindowBounds", {
                    "windowId": int(window.window_id),
                    "bounds": {"windowState": "normal"},
                })
            return True
        except Exception:
            return False
        finally:
            if ws is not None:
                try:
                    ws.close()
                except Exception:
                    pass


class CompositeBackend:
    """Prefer Win32 so a minimized window can be rescued without restoring it."""

    def __init__(self, win32: Win32Backend, cdp: CdpBackend):
        self.win32 = win32
        self.cdp = cdp

    def monitors(self) -> list[Monitor]:
        found = self.win32.monitors()
        return found or self.cdp.monitors()

    def list_windows(self) -> list[WindowState]:
        found = self.win32.list_windows()
        if found:
            return found
        return self.cdp.list_windows()

    def apply(self, window: WindowState, restore: Rect, minimized: bool, activate: bool) -> bool:
        if window.source == "win32":
            return self.win32.apply(window, restore, minimized, activate)
        return self.cdp.apply(window, restore, minimized, activate)


def keep_chrome_reachable(
    *,
    park: bool = False,
    show: bool = False,
    backend=None,
    pids: Iterable[int] | None = None,
    debug_info: dict | None = None,
) -> bool:
    """Move unreachable restore bounds on-screen. Never raises.

    Returns True when at least one Chrome window was found.
    """
    try:
        if backend is None:
            monitors = list_monitors()
            backend = CompositeBackend(
                Win32Backend(pids=pids, monitors=monitors),
                CdpBackend(debug_info=debug_info, monitors=monitors),
            )
        monitors = backend.monitors() or fallback_monitors()
        windows = backend.list_windows()
        if not windows:
            return False
        for window in windows:
            plan = plan_window_update(window, monitors, park=park, show=show)
            if not plan:
                continue
            backend.apply(
                window,
                plan["restore"],
                plan["minimized"],
                plan["activate"],
            )
        return True
    except Exception:
        return False
