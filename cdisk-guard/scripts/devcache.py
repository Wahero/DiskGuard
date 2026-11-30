#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""開發者快取目錄識別（純 stdlib）。

只有在快取目錄的上一層目錄存在對應專案標記時才識別；不遞迴尋找標記，
也不跟隨符號連結、junction 或其他 reparse point。這裡只負責識別與說明，
不執行刪除，也不改變任何目錄的風險分級或預設選取狀態。
"""
from __future__ import annotations

import fnmatch
import os
import stat
from typing import Optional


# kind 使用規範化後的目錄名；值為上一層目錄可接受的專案標記。
_RULES = {
    'node_modules': ('package.json', 'package-lock.json', 'yarn.lock',
                     'pnpm-lock.yaml'),
    '.venv': ('pyproject.toml', 'requirements.txt', 'setup.py', 'Pipfile'),
    'venv': ('pyproject.toml', 'requirements.txt', 'setup.py', 'Pipfile'),
    '.tox': ('pyproject.toml', 'requirements.txt', 'setup.py', 'Pipfile'),
    'target': ('Cargo.toml', 'Cargo.lock'),
    '.next': ('package.json',),
    '.nuxt': ('package.json',),
    '.svelte-kit': ('package.json',),
    '.angular': ('package.json',),
    '.turbo': ('package.json',),
    '.gradle': ('build.gradle', 'settings.gradle'),
    'build': ('build.gradle', 'settings.gradle'),
    'bin': ('*.csproj', '*.sln'),
    'obj': ('*.csproj', '*.sln'),
    'vendor': ('composer.json', 'go.mod'),
}

SUPPORTED_KINDS = tuple(_RULES)

_DETAILS = {
    'node_modules': 'Node.js 專案依賴目錄',
    '.venv': 'Python 虛擬環境',
    'venv': 'Python 虛擬環境',
    '.tox': 'Python 測試環境',
    'target': 'Rust 專案建置產物',
    '.next': 'Next.js 建置與快取',
    '.nuxt': 'Nuxt 建置與快取',
    '.svelte-kit': 'SvelteKit 建置與快取',
    '.angular': 'Angular 建置與快取',
    '.turbo': 'Turbo 建置快取',
    '.gradle': 'Gradle 專案快取',
    'build': 'Gradle 專案建置產物',
    'bin': '.NET 專案建置產物',
    'obj': '.NET 專案建置中間產物',
    'vendor': 'PHP／Go 專案依賴目錄',
}

_REPARSE_POINT = getattr(stat, 'FILE_ATTRIBUTE_REPARSE_POINT', 0x400)
_UNKNOWN_DESCRIPTION = (
    '未知開發者快取種類：不視為可重建，不預設勾選；請先確認內容與風險。'
)

__all__ = ['SUPPORTED_KINDS', 'cache_kind', 'describe']


def _path_text(value) -> Optional[str]:
    """接受 str／path-like；空值、位元組路徑中的 NUL 或錯誤型態皆拒絕。"""
    try:
        path = os.fsdecode(os.fspath(value))
    except (TypeError, ValueError):
        return None
    if not path or '\x00' in path:
        return None
    return path


def _plain_stat(path):
    """取得不跟隨連結的 stat；連結、junction 與 reparse point 回 None。"""
    try:
        result = os.lstat(path)
    except (OSError, TypeError, ValueError):
        return None
    if stat.S_ISLNK(result.st_mode) or \
            getattr(result, 'st_file_attributes', 0) & _REPARSE_POINT:
        return None
    return result


def _plain_dir(path) -> bool:
    result = _plain_stat(path)
    return result is not None and stat.S_ISDIR(result.st_mode)


def _marker_file(path) -> bool:
    """標記必須是本層的普通檔案；存在性以 os.path.isfile 判定。"""
    result = _plain_stat(path)
    if result is None or not stat.S_ISREG(result.st_mode):
        return False
    try:
        return os.path.isfile(path)
    except (OSError, TypeError, ValueError):
        return False


def _has_marker(parent_dir, patterns) -> bool:
    for pattern in patterns:
        if not pattern.startswith('*'):
            if _marker_file(os.path.join(parent_dir, pattern)):
                return True
            continue

        # 通配只掃描上一層，不遞迴；DirEntry 路徑也逐一排除連結。
        try:
            with os.scandir(parent_dir) as entries:
                for entry in entries:
                    if fnmatch.fnmatchcase(entry.name.casefold(),
                                           pattern.casefold()) and \
                            _marker_file(entry.path):
                        return True
        except (OSError, TypeError, ValueError):
            return False
    return False


def cache_kind(parent_dir, name) -> Optional[str]:
    """識別 ``parent_dir/name`` 開發者快取，回傳規範 kind；否則回 None。

    ``name`` 必須是單一目錄名（不分大小寫），且該目錄與上一層目錄都必須是
    非連結的一般目錄。專案標記只接受上一層的普通檔案；普通 ``dist`` 與
    沒有對應標記的 ``build`` 都不會被識別。
    """
    parent = _path_text(parent_dir)
    cache_name = _path_text(name)
    if parent is None or cache_name is None:
        return None
    if cache_name in (os.curdir, os.pardir) or '/' in cache_name or \
            '\\' in cache_name or os.path.basename(cache_name) != cache_name:
        return None

    kind = cache_name.casefold()
    patterns = _RULES.get(kind)
    if patterns is None:
        return None
    if not _plain_dir(parent) or not _plain_dir(os.path.join(parent, cache_name)):
        return None
    return kind if _has_marker(parent, patterns) else None


def describe(kind) -> str:
    """回傳繁體中文安全說明；未知種類使用保守說明。"""
    key = kind.casefold() if isinstance(kind, str) else ''
    detail = _DETAILS.get(key)
    if detail is None:
        return _UNKNOWN_DESCRIPTION
    return (
        '%s（%s）通常可重建；歸類為 B 級（需確認），不預設勾選。'
        '刪除前請確認專案不再使用，並保留原始碼與鎖定檔；'
        '之後視需要重新安裝依賴或執行建置。'
    ) % (detail, key)
