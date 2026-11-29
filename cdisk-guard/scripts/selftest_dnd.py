#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""pet_dnd 隔離回歸測試；不啟動 UI、不讀取真實前景視窗、不修改使用者設定。"""
import ctypes
import datetime
import os
import sys
import unittest
from unittest import mock


HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import pet_dnd as D


EMPTY_FOREGROUND = {
    "hwnd": 0,
    "pid": 0,
    "process": "",
    "title": "",
    "fullscreen": False,
}


def at(hour, minute=0, second=0):
    return datetime.datetime(2026, 11, 29, hour, minute, second)


class ConfigTests(unittest.TestCase):
    def test_defaults_are_complete_and_independent(self):
        normalized = D.normalize_config()
        self.assertEqual(normalized, D.DEFAULT_DND)
        self.assertIsNot(normalized["game_processes"],
                         D.DEFAULT_DND["game_processes"])
        normalized["game_processes"].append("changed.exe")
        self.assertNotIn("changed.exe", D.DEFAULT_DND["game_processes"])
        for process in ("steam.exe", "epicgameslauncher.exe", "battle.net.exe",
                        "riotclientservices.exe", "valorant-win64-shipping.exe",
                        "gta5.exe", "minecraft.exe"):
            self.assertIn(process, D.DEFAULT_DND["game_processes"])

    def test_partial_config_merges_and_normalizes_processes(self):
        raw = {"enabled": False, "check_interval_sec": 0.5,
               "game_processes": [" GAME.EXE ", "Other", "game.exe"]}
        result = D.normalize_config(raw)
        self.assertFalse(result["enabled"])
        self.assertEqual(result["start"], "22:00")
        self.assertEqual(result["end"], "08:00")
        self.assertEqual(result["check_interval_sec"], 0.5)
        self.assertEqual(result["game_processes"], ["game.exe", "other.exe"])
        self.assertEqual(raw["game_processes"], [" GAME.EXE ", "Other", "game.exe"])

    def test_unknown_keys_are_ignored_for_forward_compatibility(self):
        result = D.normalize_config({"future_option": {"value": 1}})
        self.assertEqual(result, D.DEFAULT_DND)

    def test_invalid_config_raises_value_error(self):
        invalid = [
            [],
            "enabled",
            {"enabled": 1},
            {"fullscreen": "true"},
            {"games": None},
            {"schedule": 0},
            {"start": "24:00"},
            {"start": "22:0"},
            {"start": "22:00:00"},
            {"start": 2200},
            {"end": "12:60"},
            {"end": None},
            {"check_interval_sec": 0},
            {"check_interval_sec": -1},
            {"check_interval_sec": True},
            {"check_interval_sec": "5"},
            {"check_interval_sec": float("inf")},
            {"check_interval_sec": float("nan")},
            {"game_processes": "steam.exe"},
            {"game_processes": [""]},
            {"game_processes": ["   "]},
            {"game_processes": [".exe"]},
            {"game_processes": [123]},
            {"game_processes": [r"C:\Games\game.exe"]},
            {"game_processes": ["bad:name.exe"]},
        ]
        for raw in invalid:
            with self.subTest(raw=raw):
                with self.assertRaises(ValueError):
                    D.normalize_config(raw)

    def test_empty_game_list_is_valid(self):
        result = D.normalize_config({"game_processes": []})
        self.assertEqual(result["game_processes"], [])


class ScheduleTests(unittest.TestCase):
    def test_cross_midnight_boundaries(self):
        cases = [
            (at(21, 59, 59), False),
            (at(22, 0), True),
            (at(23, 59), True),
            (at(0, 0), True),
            (at(7, 59, 59), True),
            (at(8, 0), False),
            (at(12, 0), False),
        ]
        for now, expected in cases:
            with self.subTest(now=now):
                self.assertEqual(D.schedule_active("22:00", "08:00", now), expected)

    def test_same_day_boundaries(self):
        for now, expected in ((at(8, 59), False), (at(9, 0), True),
                              (at(16, 59, 59), True), (at(17, 0), False)):
            with self.subTest(now=now):
                self.assertEqual(D.schedule_active("09:00", "17:00", now), expected)

    def test_equal_start_end_means_all_day(self):
        for value in (datetime.time(0, 0), datetime.time(12, 34),
                      datetime.time(23, 59, 59)):
            with self.subTest(now=value):
                self.assertTrue(D.schedule_active("06:30", "06:30", value))

    def test_time_and_aware_datetime_are_accepted(self):
        aware = at(23, 0).replace(tzinfo=datetime.timezone(
            datetime.timedelta(hours=8)))
        self.assertTrue(D.schedule_active("22:00", "08:00", aware))
        self.assertTrue(D.schedule_active("22:00", "08:00", datetime.time(1, 2)))

    def test_invalid_schedule_arguments_raise_value_error(self):
        for start, end, now in (("9:00", "17:00", at(12)),
                                ("09:00", "25:00", at(12)),
                                ("09:00", "17:00", "12:00")):
            with self.subTest(start=start, end=end, now=now):
                with self.assertRaises(ValueError):
                    D.schedule_active(start, end, now)


class EvaluateTests(unittest.TestCase):
    def test_disabled_short_circuits_all_detection(self):
        with mock.patch.object(D, "get_foreground") as foreground:
            result = D.evaluate({"enabled": False}, now=at(23),
                                foreground={"fullscreen": True,
                                            "process": "steam.exe"})
        self.assertEqual(result, (False, "disabled"))
        foreground.assert_not_called()

    def test_fullscreen_game_schedule_and_none_reasons(self):
        cases = [
            ({"fullscreen": True, "games": True, "schedule": False},
             {"fullscreen": True, "process": "steam.exe"}, at(12),
             (True, "fullscreen")),
            ({"fullscreen": True, "games": True, "schedule": False},
             {"fullscreen": False, "process": "STEAM.EXE"}, at(12),
             (True, "game")),
            ({"fullscreen": False, "games": False, "schedule": True},
             {}, at(23), (True, "schedule")),
            ({"fullscreen": True, "games": True, "schedule": True},
             {"fullscreen": False, "process": "notepad.exe"}, at(12),
             (False, "none")),
        ]
        for config, foreground, now, expected in cases:
            with self.subTest(expected=expected):
                self.assertEqual(D.evaluate(config, now=now,
                                            foreground=foreground), expected)

    def test_game_detection_accepts_process_path_and_custom_list(self):
        config = {"games": True, "fullscreen": False,
                  "game_processes": ["MyGame"]}
        foreground = {"fullscreen": False,
                      "process": r"D:\Games\MYGAME.EXE"}
        self.assertEqual(D.evaluate(config, now=at(12), foreground=foreground),
                         (True, "game"))

    def test_detection_flags_can_disable_fullscreen_and_games(self):
        foreground = {"fullscreen": True, "process": "steam.exe"}
        self.assertEqual(D.evaluate({"fullscreen": False, "games": False},
                                    now=at(12), foreground=foreground),
                         (False, "none"))

    def test_equal_schedule_boundaries_means_all_day(self):
        result = D.evaluate({"schedule": True, "start": "03:00", "end": "03:00",
                             "fullscreen": False, "games": False}, now=at(12))
        self.assertEqual(result, (True, "schedule"))

    def test_foreground_lookup_failure_degrades_to_schedule_or_none(self):
        with mock.patch.object(D, "get_foreground", side_effect=RuntimeError("boom")):
            self.assertEqual(D.evaluate({"schedule": True}, now=at(23)),
                             (True, "schedule"))
            self.assertEqual(D.evaluate({"schedule": True}, now=at(12)),
                             (False, "none"))

    def test_explicit_empty_foreground_does_not_trigger_lookup(self):
        with mock.patch.object(D, "get_foreground") as foreground:
            self.assertEqual(D.evaluate({}, now=at(12), foreground={}),
                             (False, "none"))
        foreground.assert_not_called()

    def test_invalid_config_raises_value_error(self):
        with self.assertRaises(ValueError):
            D.evaluate({"start": "25:00"}, foreground={})


class ForegroundTests(unittest.TestCase):
    HWND = 0x1234
    MONITOR = 0x5678
    PID = 4242
    HANDLE = 0x9ABC

    def setUp(self):
        self.user32 = mock.Mock()
        self.kernel32 = mock.Mock()
        for patcher in (mock.patch.object(D, "user32", self.user32),
                        mock.patch.object(D, "kernel32", self.kernel32)):
            patcher.start()
            self.addCleanup(patcher.stop)
        self._install_fake_api()

    def _fill_unicode(self, value):
        def fill(_hwnd, buffer, _size):
            buffer.value = value
            return len(value)
        return fill

    def _install_fake_api(self, window_class="GameWindowClass",
                          process_path=r"D:\Games\TestGame.exe",
                          title="Test Game"):
        self.user32.reset_mock(side_effect=True)
        self.kernel32.reset_mock(side_effect=True)
        self.user32.GetForegroundWindow.return_value = self.HWND
        self.user32.GetClassNameW.side_effect = self._fill_unicode(window_class)
        self.user32.GetWindowTextLengthW.return_value = len(title)
        self.user32.GetWindowTextW.side_effect = self._fill_unicode(title)
        self.user32.GetWindowThreadProcessId.side_effect = self._set_pid
        self.user32.GetWindowRect.side_effect = self._set_window_rect(0, 0, 1920, 1080)
        self.user32.MonitorFromWindow.return_value = self.MONITOR
        self.user32.GetMonitorInfoW.side_effect = self._set_monitor(0, 0, 1920, 1080)
        self.kernel32.OpenProcess.return_value = self.HANDLE
        self.kernel32.QueryFullProcessImageNameW.side_effect = self._set_process_path(
            process_path)
        self.kernel32.CloseHandle.return_value = True

    def _set_pid(self, _hwnd, pid_pointer):
        pid_pointer._obj.value = self.PID
        return 100

    def _set_process_path(self, path):
        def query(_handle, _flags, buffer, size_pointer):
            buffer.value = path
            ctypes.cast(size_pointer, ctypes.POINTER(ctypes.c_ulong)).contents.value = len(path)
            return True
        return query

    def _set_window_rect(self, left, top, right, bottom):
        def get_rect(_hwnd, pointer):
            rect = pointer._obj
            rect.left, rect.top, rect.right, rect.bottom = left, top, right, bottom
            return True
        return get_rect

    def _set_monitor(self, left, top, right, bottom):
        def get_info(monitor, pointer):
            self.assertEqual(monitor, self.MONITOR)
            info = pointer._obj
            self.assertEqual(info.cbSize, ctypes.sizeof(D.MONITORINFO))
            info.rcMonitor.left = left
            info.rcMonitor.top = top
            info.rcMonitor.right = right
            info.rcMonitor.bottom = bottom
            return True
        return get_info

    def test_fullscreen_foreground_shape_and_winapi_usage(self):
        result = D.get_foreground()
        self.assertEqual(result, {
            "hwnd": self.HWND,
            "pid": self.PID,
            "process": "TestGame.exe",
            "title": "Test Game",
            "fullscreen": True,
        })
        self.user32.GetForegroundWindow.assert_called_once_with()
        self.user32.MonitorFromWindow.assert_called_once_with(
            self.HWND, D._MONITOR_DEFAULTTONEAREST)
        self.kernel32.OpenProcess.assert_called_once_with(
            D._PROCESS_QUERY_LIMITED_INFORMATION, False, self.PID)
        self.kernel32.QueryFullProcessImageNameW.assert_called_once()
        self.kernel32.CloseHandle.assert_called_once_with(self.HANDLE)

    def test_fullscreen_coverage_threshold_and_intersection(self):
        cases = [
            ((0, 0, 1920, 1080), True),
            ((0, 0, 1824, 1080), True),   # exactly 95%
            ((0, 0, 1823, 1080), False),
            ((-100, 0, 1820, 1080), False),
            ((-100, -100, 2020, 1180), True),
            ((1920, 1080, 2000, 1100), False),
            ((0, 0, 0, 1080), False),
        ]
        for rect, expected in cases:
            with self.subTest(rect=rect):
                self.user32.GetWindowRect.side_effect = self._set_window_rect(*rect)
                self.assertEqual(D.get_foreground()["fullscreen"], expected)

    def test_monitor_with_negative_origin(self):
        self.user32.GetWindowRect.side_effect = self._set_window_rect(
            -1920, 0, 0, 1080)
        self.user32.GetMonitorInfoW.side_effect = self._set_monitor(
            -1920, 0, 0, 1080)
        self.assertTrue(D.get_foreground()["fullscreen"])

    def test_desktop_taskbar_and_pet_classes_are_excluded(self):
        for class_name in ("Progman", "WorkerW", "Shell_TrayWnd",
                           "Shell_SecondaryTrayWnd", "DiskGuardPetClass"):
            with self.subTest(class_name=class_name):
                self._install_fake_api(window_class=class_name)
                result = D.get_foreground()
                self.assertEqual(result["hwnd"], self.HWND)
                self.assertEqual(result["process"], "TestGame.exe")
                self.assertFalse(result["fullscreen"])
                self.user32.GetWindowRect.assert_not_called()

    def test_explorer_desktop_is_excluded(self):
        self._install_fake_api(window_class="SysListView32",
                               process_path=r"C:\Windows\explorer.exe",
                               title="FolderView")
        self.assertFalse(D.get_foreground()["fullscreen"])
        self._install_fake_api(window_class="SomeClass",
                               process_path=r"C:\Windows\explorer.exe",
                               title="Program Manager")
        self.assertFalse(D.get_foreground()["fullscreen"])

    def test_maximized_explorer_is_not_blanket_excluded(self):
        self._install_fake_api(window_class="CabinetWClass",
                               process_path=r"C:\Windows\explorer.exe",
                               title="Documents")
        self.assertTrue(D.get_foreground()["fullscreen"])

    def test_no_foreground_window_returns_empty_values(self):
        self.user32.GetForegroundWindow.return_value = 0
        self.assertEqual(D.get_foreground(), EMPTY_FOREGROUND)

    def test_missing_win32_libraries_return_empty_values(self):
        with mock.patch.object(D, "user32", None), \
                mock.patch.object(D, "kernel32", None):
            self.assertEqual(D.get_foreground(), EMPTY_FOREGROUND)

    def test_failed_win32_calls_return_empty_values(self):
        cases = [
            (self.user32.GetClassNameW, False),
            (self.user32.GetWindowThreadProcessId, 0),
            (self.user32.GetWindowRect, False),
            (self.user32.MonitorFromWindow, 0),
            (self.user32.GetMonitorInfoW, False),
            (self.kernel32.OpenProcess, 0),
            (self.kernel32.QueryFullProcessImageNameW, False),
        ]
        for function, return_value in cases:
            with self.subTest(function=function):
                self._install_fake_api()
                function.side_effect = None
                function.return_value = return_value
                self.assertEqual(D.get_foreground(), EMPTY_FOREGROUND)

    def test_win32_exceptions_never_escape(self):
        functions = (
            self.user32.GetForegroundWindow,
            self.user32.GetClassNameW,
            self.user32.GetWindowTextLengthW,
            self.user32.GetWindowThreadProcessId,
            self.user32.GetWindowRect,
            self.user32.MonitorFromWindow,
            self.user32.GetMonitorInfoW,
            self.kernel32.OpenProcess,
            self.kernel32.QueryFullProcessImageNameW,
        )
        for function in functions:
            with self.subTest(function=function):
                self._install_fake_api()
                function.side_effect = RuntimeError("forced Win32 failure")
                self.assertEqual(D.get_foreground(), EMPTY_FOREGROUND)

    def test_process_handle_is_closed_when_query_raises(self):
        self.kernel32.QueryFullProcessImageNameW.side_effect = RuntimeError("boom")
        self.assertEqual(D.get_foreground(), EMPTY_FOREGROUND)
        self.kernel32.CloseHandle.assert_called_once_with(self.HANDLE)

    def test_empty_title_remains_valid(self):
        self._install_fake_api(title="")
        result = D.get_foreground()
        self.assertEqual(result["title"], "")
        self.assertTrue(result["fullscreen"])

    def test_invalid_monitor_rectangle_returns_empty_values(self):
        self.user32.GetMonitorInfoW.side_effect = self._set_monitor(0, 0, 0, 1080)
        self.assertEqual(D.get_foreground(), EMPTY_FOREGROUND)


if __name__ == "__main__":
    unittest.main(verbosity=2)
