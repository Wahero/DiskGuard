#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""DiskGuard 桌寵智能免打擾判定（純標準函式庫）。

本模組只負責讀取設定與判斷，不建立視窗、不啟動執行緒，也不修改設定檔。
Win32 API 不可用或呼叫失敗時，前景資訊會降級為空值，排程判定仍可運作。
"""
import ctypes
import datetime
import math
import ntpath
import os
import re
from collections.abc import Mapping
from ctypes import wintypes


DEFAULT_DND = {
    "enabled": True,
    "fullscreen": True,
    "games": True,
    "schedule": False,
    "start": "22:00",
    "end": "08:00",
    "check_interval_sec": 5,
    "game_processes": [
        "steam.exe",
        "steamwebhelper.exe",
        "epicgameslauncher.exe",
        "battle.net.exe",
        "riotclientservices.exe",
        "riotclientux.exe",
        "leagueclient.exe",
        "league of legends.exe",
        "valorant-win64-shipping.exe",
        "gta5.exe",
        "gtav.exe",
        "minecraft.exe",
        "minecraftlauncher.exe",
        "ubisoftconnect.exe",
        "upc.exe",
        "origin.exe",
        "eadesktop.exe",
        "galaxyclient.exe",
        "robloxplayerbeta.exe",
        "cs2.exe",
        "csgo.exe",
        "dota2.exe",
        "overwatch.exe",
        "fortniteclient-win64-shipping.exe",
        "rocketleague.exe",
        "genshinimpact.exe",
        "starrail.exe",
        "wuwa.exe",
        "zenlesszonezero.exe",
    ],
}

__all__ = [
    "DEFAULT_DND",
    "normalize_config",
    "schedule_active",
    "get_foreground",
    "evaluate",
]

_FULLSCREEN_MIN_COVERAGE = 0.95
_MONITOR_DEFAULTTONEAREST = 2
_PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
_MAX_PROCESS_PATH_CHARS = 32768
_TIME_RE = re.compile(r"(?:[01][0-9]|2[0-3]):[0-5][0-9]\Z")
_PROCESS_RE = re.compile(r'[^<>:"/\\|?*\x00-\x1f]+\Z')
_EXCLUDED_WINDOW_CLASSES = frozenset({
    "progman",
    "workerw",
    "shell_traywnd",
    "shell_secondarytraywnd",
    "diskguardpetclass",
})
_EXPLORER_DESKTOP_CLASSES = frozenset({"syslistview32"})


class RECT(ctypes.Structure):
    _fields_ = [
        ("left", ctypes.c_long),
        ("top", ctypes.c_long),
        ("right", ctypes.c_long),
        ("bottom", ctypes.c_long),
    ]


class MONITORINFO(ctypes.Structure):
    _fields_ = [
        ("cbSize", wintypes.DWORD),
        ("rcMonitor", RECT),
        ("rcWork", RECT),
        ("dwFlags", wintypes.DWORD),
    ]


# 使用 c_void_p 保存 HWND/HMONITOR/HANDLE，避免 64 位元截斷，也避開
# 部分 Python 版本 wintypes 未提供 HWND 別名的問題。
_HWND = ctypes.c_void_p
_HMONITOR = ctypes.c_void_p
_HANDLE = ctypes.c_void_p

user32 = None
kernel32 = None
if os.name == "nt":
    try:
        user32 = ctypes.WinDLL("user32", use_last_error=True)
    except (OSError, AttributeError):
        pass
    try:
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    except (OSError, AttributeError):
        pass


def _empty_foreground():
    return {
        "hwnd": 0,
        "pid": 0,
        "process": "",
        "title": "",
        "fullscreen": False,
    }


def _normalize_time(value, field):
    if not isinstance(value, str) or not _TIME_RE.fullmatch(value):
        raise ValueError("%s must be a 24-hour HH:MM string" % field)
    return value


def _normalize_process(value):
    if not isinstance(value, str):
        raise ValueError("game_processes entries must be strings")
    name = value.strip().casefold()
    if (not name or name in {".", "..", ".exe"}
            or not _PROCESS_RE.fullmatch(name)):
        raise ValueError("invalid game process name: %r" % value)
    if not name.endswith(".exe"):
        name += ".exe"
    return name


def normalize_config(raw=None):
    """合併預設值並驗證免打擾設定；任何欄位無效都拋出 ValueError。

    raw 應為免打擾設定字典（而非整個 DiskGuard 設定檔）。未知鍵會被忽略，
    以便日後增加設定時仍可向前相容。game_processes 會統一為小寫 exe 檔名。
    """
    if raw is None:
        raw = {}
    if not isinstance(raw, Mapping):
        raise ValueError("DND config must be a mapping")

    config = dict(DEFAULT_DND)
    for key in ("enabled", "fullscreen", "games", "schedule"):
        value = raw.get(key, DEFAULT_DND[key])
        if not isinstance(value, bool):
            raise ValueError("%s must be a boolean" % key)
        config[key] = value

    config["start"] = _normalize_time(raw.get("start", DEFAULT_DND["start"]), "start")
    config["end"] = _normalize_time(raw.get("end", DEFAULT_DND["end"]), "end")

    interval = raw.get("check_interval_sec", DEFAULT_DND["check_interval_sec"])
    if isinstance(interval, bool) or not isinstance(interval, (int, float)):
        raise ValueError("check_interval_sec must be a positive number")
    try:
        finite = math.isfinite(float(interval))
    except (OverflowError, TypeError, ValueError):
        finite = False
    if not finite or interval <= 0:
        raise ValueError("check_interval_sec must be a positive finite number")
    config["check_interval_sec"] = interval

    processes = raw.get("game_processes", DEFAULT_DND["game_processes"])
    if not isinstance(processes, (list, tuple)):
        raise ValueError("game_processes must be a list or tuple")
    normalized = []
    seen = set()
    for value in processes:
        name = _normalize_process(value)
        if name not in seen:
            seen.add(name)
            normalized.append(name)
    config["game_processes"] = normalized
    return config


def _now_time(now):
    if now is None:
        return datetime.datetime.now().time()
    if isinstance(now, datetime.datetime):
        return now.time()
    if isinstance(now, datetime.time):
        return now
    raise ValueError("now must be a datetime.datetime or datetime.time")


def _minutes(value):
    return value.hour * 60 + value.minute


def schedule_active(start, end, now=None):
    """判斷當地時間是否落在排程內；支援跨午夜與全天（start == end）。"""
    start = _normalize_time(start, "start")
    end = _normalize_time(end, "end")
    current = _minutes(_now_time(now))
    start_minute = int(start[:2]) * 60 + int(start[3:])
    end_minute = int(end[:2]) * 60 + int(end[3:])

    if start_minute == end_minute:
        return True
    if start_minute < end_minute:
        return start_minute <= current < end_minute
    return current >= start_minute or current < end_minute


def _configure_winapi():
    if user32 is None or kernel32 is None:
        raise OSError("Win32 APIs are unavailable")

    signatures = (
        (user32.GetForegroundWindow, _HWND, []),
        (user32.GetWindowTextLengthW, ctypes.c_int, [_HWND]),
        (user32.GetWindowTextW, ctypes.c_int, [_HWND, wintypes.LPWSTR, ctypes.c_int]),
        (user32.GetClassNameW, ctypes.c_int, [_HWND, wintypes.LPWSTR, ctypes.c_int]),
        (user32.GetWindowThreadProcessId, wintypes.DWORD,
         [_HWND, ctypes.POINTER(wintypes.DWORD)]),
        (user32.GetWindowRect, wintypes.BOOL, [_HWND, ctypes.POINTER(RECT)]),
        (user32.MonitorFromWindow, _HMONITOR, [_HWND, wintypes.DWORD]),
        (user32.GetMonitorInfoW, wintypes.BOOL,
         [_HMONITOR, ctypes.POINTER(MONITORINFO)]),
        (kernel32.OpenProcess, _HANDLE,
         [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]),
        (kernel32.QueryFullProcessImageNameW, wintypes.BOOL,
         [_HANDLE, wintypes.DWORD, wintypes.LPWSTR,
          ctypes.POINTER(wintypes.DWORD)]),
        (kernel32.CloseHandle, wintypes.BOOL, [_HANDLE]),
    )
    for function, restype, argtypes in signatures:
        function.restype = restype
        function.argtypes = argtypes


def _window_text(hwnd):
    length = int(user32.GetWindowTextLengthW(hwnd) or 0)
    if length <= 0:
        return ""
    buffer = ctypes.create_unicode_buffer(length + 1)
    if int(user32.GetWindowTextW(hwnd, buffer, len(buffer)) or 0) <= 0:
        return ""
    return buffer.value


def _window_class(hwnd):
    buffer = ctypes.create_unicode_buffer(256)
    if int(user32.GetClassNameW(hwnd, buffer, len(buffer)) or 0) <= 0:
        return ""
    return buffer.value


def _process_name(pid):
    handle = kernel32.OpenProcess(_PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
    if not handle:
        return ""
    try:
        buffer = ctypes.create_unicode_buffer(_MAX_PROCESS_PATH_CHARS)
        size = wintypes.DWORD(len(buffer))
        if not kernel32.QueryFullProcessImageNameW(
                handle, 0, buffer, ctypes.byref(size)):
            return ""
        if not size.value:
            return ""
        return ntpath.basename(buffer.value)
    finally:
        kernel32.CloseHandle(handle)


def _excluded_window(class_name, process, title):
    window_class = class_name.strip().casefold()
    process_name = ntpath.basename(process.strip()).casefold()
    if window_class in _EXCLUDED_WINDOW_CLASSES:
        return True
    if process_name == "explorer.exe":
        if window_class in _EXPLORER_DESKTOP_CLASSES:
            return True
        if title.strip().casefold() == "program manager":
            return True
    return False


def _covers_monitor(window, monitor):
    left = max(window.left, monitor.left)
    top = max(window.top, monitor.top)
    right = min(window.right, monitor.right)
    bottom = min(window.bottom, monitor.bottom)
    window_area = (window.right - window.left) * (window.bottom - window.top)
    monitor_area = (monitor.right - monitor.left) * (monitor.bottom - monitor.top)
    if window_area <= 0 or monitor_area <= 0 or right <= left or bottom <= top:
        return False
    intersection_area = (right - left) * (bottom - top)
    return intersection_area / monitor_area >= _FULLSCREEN_MIN_COVERAGE


def get_foreground():
    """取得前景視窗、處理程序名稱及是否約覆蓋所在螢幕 95%。

    桌面、工作列與 DiskGuardPetClass 不會被判為全螢幕。任何 Win32 取得失敗
    都回傳 {hwnd: 0, pid: 0, process: '', title: '', fullscreen: False}。
    """
    try:
        _configure_winapi()
        foreground_window = user32.GetForegroundWindow()
        hwnd = int(foreground_window or 0)
        if not hwnd:
            return _empty_foreground()

        class_name = _window_class(hwnd)
        if not class_name:
            return _empty_foreground()
        title = _window_text(hwnd)

        pid_value = wintypes.DWORD()
        if (not user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid_value))
                or not pid_value.value):
            return _empty_foreground()
        pid = int(pid_value.value)
        process = _process_name(pid)
        if not process:
            return _empty_foreground()

        result = {
            "hwnd": hwnd,
            "pid": pid,
            "process": process,
            "title": title,
            "fullscreen": False,
        }
        if _excluded_window(class_name, process, title):
            return result

        window_rect = RECT()
        if not user32.GetWindowRect(hwnd, ctypes.byref(window_rect)):
            return _empty_foreground()
        monitor = user32.MonitorFromWindow(hwnd, _MONITOR_DEFAULTTONEAREST)
        if not monitor:
            return _empty_foreground()
        monitor_info = MONITORINFO()
        monitor_info.cbSize = ctypes.sizeof(MONITORINFO)
        if not user32.GetMonitorInfoW(monitor, ctypes.byref(monitor_info)):
            return _empty_foreground()
        if (monitor_info.rcMonitor.right <= monitor_info.rcMonitor.left
                or monitor_info.rcMonitor.bottom <= monitor_info.rcMonitor.top):
            return _empty_foreground()

        result["fullscreen"] = _covers_monitor(window_rect, monitor_info.rcMonitor)
        return result
    except Exception:
        return _empty_foreground()


def _process_key(value):
    if not isinstance(value, str):
        return ""
    name = ntpath.basename(value.strip()).casefold()
    if not name:
        return ""
    return name if name.endswith(".exe") else name + ".exe"


def evaluate(config, now=None, foreground=None):
    """回傳 (active, reason)，優先序為 disabled/fullscreen/game/schedule/none。"""
    config = normalize_config(config)
    if not config["enabled"]:
        return False, "disabled"

    current = now if now is not None else datetime.datetime.now()
    if config["fullscreen"] or config["games"]:
        if foreground is None:
            try:
                foreground = get_foreground()
            except Exception:
                foreground = {}
        if not isinstance(foreground, Mapping):
            foreground = {}
        try:
            if config["fullscreen"] and bool(foreground.get("fullscreen", False)):
                return True, "fullscreen"
            if config["games"]:
                process = _process_key(foreground.get("process", ""))
                if process and process in set(config["game_processes"]):
                    return True, "game"
        except Exception:
            # 呼叫方提供的 foreground 即使異常，也不應中斷排程判定。
            pass

    if config["schedule"] and schedule_active(config["start"], config["end"], current):
        return True, "schedule"
    return False, "none"


if __name__ == "__main__":
    # 保持模組可直接執行時的行為可預期，但不啟動任何常駐程式。
    print(evaluate(DEFAULT_DND))
