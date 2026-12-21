# -*- coding: utf-8 -*-
"""Radar Chrome restore bounds stay on a visible monitor.

运行：
    python -m unittest test_chrome_window -v
"""
from __future__ import annotations

import json
import unittest
from unittest import mock

import chrome_window
import collect
import login


PRIMARY = chrome_window.Monitor(
    bounds=chrome_window.Rect(0, 0, 1920, 1080),
    work=chrome_window.Rect(0, 0, 1920, 1040),
    primary=True,
)
LEFT = chrome_window.Monitor(
    bounds=chrome_window.Rect(-1920, 0, 0, 1080),
    work=chrome_window.Rect(-1920, 0, 0, 1040),
    primary=False,
)
LEFT_PRIMARY = chrome_window.Monitor(
    bounds=chrome_window.Rect(-1920, 0, 0, 1080),
    work=chrome_window.Rect(-1920, 0, 0, 1040),
    primary=True,
)
RIGHT = chrome_window.Monitor(
    bounds=chrome_window.Rect(0, 0, 1920, 1080),
    work=chrome_window.Rect(0, 0, 1920, 1040),
    primary=False,
)


def _win(left, top, width=1440, height=900, minimized=True, window_id=1, source="win32"):
    return chrome_window.WindowState(
        window_id=window_id,
        restore=chrome_window.rect_from_bounds(left, top, width, height),
        minimized=minimized,
        source=source,
    )


class TestRestoreGeometry(unittest.TestCase):
    def test_offscreen_minus_2400_misses_a_single_1920_monitor(self):
        rect = chrome_window.rect_from_bounds(-2400, 0, 1440, 900)
        self.assertFalse(chrome_window.restore_visible_on_monitors(rect, [PRIMARY]))

    def test_left_secondary_monitor_keeps_negative_coordinates_reachable(self):
        on_left = chrome_window.rect_from_bounds(-1800, 40, 1440, 900)
        self.assertTrue(chrome_window.restore_visible_on_monitors(on_left, [LEFT, PRIMARY]))
        parked = chrome_window.rect_from_bounds(-2400, 0, 1440, 900)
        # -2400 overlaps a 1920-wide left monitor, so it is still reachable there.
        self.assertTrue(chrome_window.restore_visible_on_monitors(parked, [LEFT, PRIMARY]))
        fully_left = chrome_window.rect_from_bounds(-4000, 0, 1440, 900)
        self.assertFalse(chrome_window.restore_visible_on_monitors(fully_left, [LEFT, PRIMARY]))

    def test_default_restore_follows_a_negative_primary_origin(self):
        rect = chrome_window.default_restore_rect([LEFT_PRIMARY, RIGHT])
        self.assertGreaterEqual(rect.left, -1920)
        self.assertLess(rect.left, 0)
        self.assertTrue(chrome_window.restore_visible_on_monitors(rect, [LEFT_PRIMARY, RIGHT]))

    def test_workspace_conversion_uses_primary_work_origin(self):
        work = chrome_window.Rect(-1920, 0, 0, 1040)
        screen = chrome_window.Rect(-1840, 40, -400, 940)
        local = chrome_window.screen_to_workspace(screen, work)
        self.assertEqual(local.left, 80)
        self.assertEqual(chrome_window.workspace_to_screen(local, work), screen)

    def test_reuse_rescues_minimized_offscreen_bounds_without_showing(self):
        window = _win(-2400, 0, minimized=True)
        plan = chrome_window.plan_window_update(window, [PRIMARY], park=False, show=False)
        self.assertIsNotNone(plan)
        self.assertTrue(plan["minimized"])
        self.assertFalse(plan["activate"])
        self.assertTrue(chrome_window.restore_visible_on_monitors(plan["restore"], [PRIMARY]))

    def test_reuse_leaves_an_already_reachable_minimized_window_alone(self):
        window = _win(80, 40, minimized=True)
        self.assertIsNone(chrome_window.plan_window_update(window, [PRIMARY]))

    def test_reuse_minimizes_a_shown_offscreen_window_instead_of_popping_it(self):
        window = _win(-2400, 0, minimized=False)
        plan = chrome_window.plan_window_update(window, [PRIMARY])
        self.assertTrue(plan["minimized"])
        self.assertFalse(plan["activate"])

    def test_background_park_minimizes_without_activating(self):
        window = _win(80, 40, minimized=False)
        plan = chrome_window.plan_window_update(window, [PRIMARY], park=True)
        self.assertTrue(plan["minimized"])
        self.assertFalse(plan["activate"])
        self.assertEqual(plan["restore"].left, 80)

    def test_login_show_restores_without_activating(self):
        window = _win(-2400, 0, minimized=True)
        plan = chrome_window.plan_window_update(window, [PRIMARY], show=True)
        self.assertFalse(plan["minimized"])
        self.assertFalse(plan["activate"])
        self.assertTrue(chrome_window.restore_visible_on_monitors(plan["restore"], [PRIMARY]))


class TestKeepReachable(unittest.TestCase):
    def test_reuse_moves_minimized_offscreen_window_and_does_not_focus(self):
        backend = chrome_window.FakeBackend([PRIMARY], [_win(-2400, 0, minimized=True)])
        found = chrome_window.keep_chrome_reachable(backend=backend)
        self.assertTrue(found)
        self.assertEqual(len(backend.applied), 1)
        applied = backend.applied[0]
        self.assertTrue(applied["minimized"])
        self.assertFalse(applied["activate"])
        self.assertFalse(backend.focused)
        self.assertTrue(chrome_window.restore_visible_on_monitors(applied["restore"], [PRIMARY]))
        self.assertTrue(backend.windows[0].minimized)

    def test_reuse_does_not_touch_a_window_on_the_left_monitor(self):
        backend = chrome_window.FakeBackend(
            [LEFT, PRIMARY], [_win(-1800, 40, minimized=True)],
        )
        chrome_window.keep_chrome_reachable(backend=backend)
        self.assertEqual(backend.applied, [])

    def test_park_after_background_launch_does_not_focus(self):
        backend = chrome_window.FakeBackend([PRIMARY], [_win(80, 40, minimized=False)])
        chrome_window.keep_chrome_reachable(park=True, backend=backend)
        self.assertEqual(len(backend.applied), 1)
        self.assertTrue(backend.applied[0]["minimized"])
        self.assertFalse(backend.applied[0]["activate"])
        self.assertFalse(backend.focused)

    def test_cdp_backend_refuses_to_rewrite_a_minimized_window(self):
        calls: list[dict] = []

        class FakeWS:
            def send(self, payload):
                calls.append(json.loads(payload))

            def recv(self):
                last = calls[-1]
                method = last["method"]
                if method == "Target.getTargets":
                    result = {"targetInfos": [{"type": "page", "targetId": "t1"}]}
                elif method == "Browser.getWindowForTarget":
                    result = {
                        "windowId": 7,
                        "bounds": {
                            "left": -2400, "top": 0, "width": 1440, "height": 900,
                            "windowState": "minimized",
                        },
                    }
                else:
                    result = {}
                return json.dumps({"id": last["id"], "result": result})

            def close(self):
                return None

        backend = chrome_window.CdpBackend(
            debug_info={"webSocketDebuggerUrl": "ws://127.0.0.1:9333/devtools/browser/x"},
            monitors=[PRIMARY],
            connect=lambda _url: FakeWS(),
        )
        windows = backend.list_windows()
        self.assertEqual(len(windows), 1)
        self.assertTrue(windows[0].minimized)
        self.assertEqual(windows[0].restore.left, -2400)
        ok = backend.apply(
            windows[0],
            chrome_window.default_restore_rect([PRIMARY]),
            minimized=True,
            activate=False,
        )
        self.assertFalse(ok)
        methods = [row["method"] for row in calls]
        self.assertNotIn("Browser.setWindowBounds", methods)
        self.assertNotIn("Page.bringToFront", methods)
        self.assertNotIn("Target.activateTarget", methods)

    def test_cdp_can_park_a_normal_offscreen_window_without_activate(self):
        calls: list[dict] = []

        class FakeWS:
            def send(self, payload):
                calls.append(json.loads(payload))

            def recv(self):
                last = calls[-1]
                return json.dumps({"id": last["id"], "result": {}})

            def close(self):
                return None

        backend = chrome_window.CdpBackend(
            debug_info={"webSocketDebuggerUrl": "ws://127.0.0.1:9333/devtools/browser/x"},
            monitors=[PRIMARY],
            connect=lambda _url: FakeWS(),
        )
        window = _win(-2400, 0, minimized=False, window_id=3, source="cdp")
        ok = backend.apply(
            window,
            chrome_window.default_restore_rect([PRIMARY]),
            minimized=True,
            activate=False,
        )
        self.assertTrue(ok)
        methods = [row["method"] for row in calls]
        self.assertEqual(methods, ["Browser.setWindowBounds", "Browser.setWindowBounds"])
        self.assertEqual(calls[0]["params"]["bounds"]["windowState"], "normal")
        self.assertGreaterEqual(calls[0]["params"]["bounds"]["left"], 0)
        self.assertEqual(calls[1]["params"]["bounds"], {"windowState": "minimized"})
        self.assertNotIn("Target.activateTarget", methods)

    def test_win32_apply_sets_placement_and_never_foregrounds_when_not_activating(self):
        recorded = {"placement": None, "foreground": 0}

        class FakeUser32:
            def GetWindowPlacement(self, hwnd, place_ptr):
                place = place_ptr._obj
                place.flags = 0
                place.showCmd = chrome_window.SW_SHOWMINIMIZED
                place.rcNormalPosition.left = -2400
                place.rcNormalPosition.top = 0
                place.rcNormalPosition.right = -960
                place.rcNormalPosition.bottom = 900
                return 1

            def SetWindowPlacement(self, hwnd, place_ptr):
                place = place_ptr._obj
                recorded["placement"] = {
                    "showCmd": int(place.showCmd),
                    "left": int(place.rcNormalPosition.left),
                    "top": int(place.rcNormalPosition.top),
                    "right": int(place.rcNormalPosition.right),
                    "bottom": int(place.rcNormalPosition.bottom),
                }
                return 1

            def SetForegroundWindow(self, hwnd):
                recorded["foreground"] += 1
                return 1

        fake = FakeUser32()
        with mock.patch.object(chrome_window, "_win32_available", return_value=True), \
             mock.patch("ctypes.windll", create=True) as windll:
            windll.user32 = fake
            ok = chrome_window._win32_apply(
                42,
                chrome_window.default_restore_rect([PRIMARY]),
                minimized=True,
                activate=False,
                monitors=[PRIMARY],
            )
        self.assertTrue(ok)
        self.assertEqual(recorded["foreground"], 0)
        self.assertEqual(recorded["placement"]["showCmd"], chrome_window.SW_SHOWMINNOACTIVE)
        self.assertGreaterEqual(recorded["placement"]["left"], 0)
        self.assertGreaterEqual(recorded["placement"]["top"], 0)


class TestEnsureBrowserWindow(unittest.TestCase):
    def test_reuse_rescues_offscreen_restore_bounds(self):
        with mock.patch.object(collect, "_browser_ready", return_value=True), \
             mock.patch.object(collect.subprocess, "Popen") as popen, \
             mock.patch.object(collect, "_close_profile_chrome") as killed, \
             mock.patch.object(collect, "_sync_radar_window") as sync:
            collect.ensure_browser()
        popen.assert_not_called()
        killed.assert_not_called()
        sync.assert_called_once_with(onscreen=False, launched=False)

    def test_background_launch_starts_minimized_on_screen_not_at_minus_2400(self):
        launched: list[list[str]] = []

        def ready():
            ready.n += 1
            return ready.n >= 3

        ready.n = 0

        def popen(argv, close_fds=True):
            launched.append(list(argv))
            return mock.Mock()

        with mock.patch.object(collect, "_browser_ready", side_effect=ready), \
             mock.patch.object(collect, "_close_profile_chrome", return_value=0), \
             mock.patch.object(collect, "find_chrome", return_value="chrome.exe"), \
             mock.patch.object(collect.subprocess, "Popen", side_effect=popen), \
             mock.patch.object(collect.time, "sleep"), \
             mock.patch.object(collect, "_sync_radar_window") as sync, \
             mock.patch.object(collect, "_background_window_position", return_value="80,40"):
            collect.ensure_browser(onscreen=False)
        self.assertTrue(launched)
        joined = " ".join(launched[0])
        self.assertNotIn("-2400", joined)
        self.assertIn("--window-position=80,40", joined)
        self.assertIn("--start-minimized", joined)
        sync.assert_called_once_with(onscreen=False, launched=True)

    def test_login_launch_stays_onscreen_and_is_not_started_minimized(self):
        launched: list[list[str]] = []

        def ready():
            ready.n += 1
            return ready.n >= 3

        ready.n = 0

        def popen(argv, close_fds=True):
            launched.append(list(argv))
            return mock.Mock()

        with mock.patch.object(collect, "_browser_ready", side_effect=ready), \
             mock.patch.object(collect, "_close_profile_chrome", return_value=0), \
             mock.patch.object(collect, "find_chrome", return_value="chrome.exe"), \
             mock.patch.object(collect.subprocess, "Popen", side_effect=popen), \
             mock.patch.object(collect.time, "sleep"), \
             mock.patch.object(collect, "_sync_radar_window") as sync:
            collect.ensure_browser(onscreen=True)
        joined = " ".join(launched[0])
        self.assertIn("--window-position=80,40", joined)
        self.assertNotIn("--start-minimized", joined)
        self.assertNotIn("-2400", joined)
        sync.assert_called_once_with(onscreen=True, launched=True)

    def test_bring_onscreen_still_raises_and_focuses_for_login(self):
        page = mock.Mock()
        login.bring_onscreen(page)
        page.set.window.normal.assert_called()
        page.set.window.location.assert_called_with(80, 40)
        page.set.window.size.assert_called_with(1400, 920)
        page.latest_tab.run_cdp.assert_called_with("Page.bringToFront")


if __name__ == "__main__":
    unittest.main()
