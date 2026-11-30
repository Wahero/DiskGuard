# -*- coding: utf-8 -*-
"""空間計量的地面真值：硬連結去重、稀疏／壓縮校正。

為甚麼需要這個模組
------------------
全盤掃描用 ``DirEntry.stat()`` 按路徑累加 ``st_size``，有兩個結構性誤差：

1. **硬連結重複計數**：同一份資料被多個路徑引用（npm 的 ``_npx`` → ``_cacache``、
   ``WinSxS`` → ``System32``、pnpm store、``robocopy /create`` 備份），
   按路徑加就會算兩次以上。
2. **稀疏／壓縮虛高**：``st_size`` 是邏輯大小；WSL 的 ``ext4.vhdx``、虛擬機磁碟、
   NTFS 壓縮檔的實體佔用可能遠小於它。

最關鍵的一點（踩過才知道）
--------------------------
Windows 的 ``DirEntry.stat()`` **不提供 ino／nlink**——資料來自 ``FindFirstFile``
的 ``WIN32_FIND_DATA``，裡面沒有這兩個欄位，CPython 一律填 0。
所以 ``e.stat().st_nlink > 1`` 永遠是 False，看起來就像「本機沒有硬連結」。
必須用 ``os.stat()``（CreateFile → ``GetFileInformationByHandle``）才有真值，
代價是每個檔案一次開啟。

計量語義
--------
``logical``    按路徑累加的邏輯大小（舊報告的口徑）
``dedup``      同一 ``(st_dev, st_ino)`` 只計一次
``dup``        ``logical - dedup``，硬連結造成的虛高
``sparse``     邏輯減實體（稀疏／壓縮；僅對 >= ``alloc_over`` 的檔案查）
``slack``      實體減邏輯（簇鬆弛；同一批檔案順帶算出，方向與 sparse 相反）
``partial``    nlink 大於「在 root 內出現次數」的 inode 總量——刪掉 root 內那個連結
               並不會釋放資料塊（``_npx`` 就是這種）
``releasable`` 整批刪掉真正能還給系統的量 = ``dedup - sparse - partial``
               （刻意不加回 slack：寧可低估，不誇大）

最後一項才是「可釋放空間」的正確答案；前四項用來向使用者解釋差異來源。
"""

import ctypes
import os
import stat
import time
from ctypes import wintypes

MB = 1024 * 1024
GB = 1024 * MB

# 檔案屬性：FILE_ATTRIBUTE_REPARSE_POINT（junction／symlink），不跟隨
REPARSE_POINT = 0x400

_k32 = ctypes.WinDLL('kernel32', use_last_error=True)

# ---- 真實分配大小：GetFileInformationByHandleEx(FileStandardInfo) ----------
# 為甚麼不用 GetCompressedFileSizeW：那個只反映「壓縮後大小」，未壓縮的檔案
# 直接回邏輯大小，**簇鬆弛完全看不到**。實測 4200 B 的檔案實際佔 8192 B
# （2 個 4 KB 簇），GetCompressedFileSizeW 仍回 4200。稀疏檔兩者都回 0，
# 所以它只在稀疏／壓縮場景「看起來正確」，一旦換成普通小檔就失真。
FILE_READ_ATTRIBUTES = 0x80
FILE_SHARE_ALL = 0x7
OPEN_EXISTING = 3
FILE_FLAG_BACKUP_SEMANTICS = 0x02000000
FileStandardInfo = 1
INVALID_HANDLE = (wintypes.HANDLE(-1).value, -1)


class _FILE_STANDARD_INFO(ctypes.Structure):
    _fields_ = [('AllocationSize', ctypes.c_longlong),
                ('EndOfFile', ctypes.c_longlong),
                ('NumberOfLinks', wintypes.DWORD),
                ('DeletePending', wintypes.BOOLEAN),
                ('Directory', wintypes.BOOLEAN)]


_CreateFileW = _k32.CreateFileW
_CreateFileW.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD,
                         ctypes.c_void_p, wintypes.DWORD, wintypes.DWORD,
                         wintypes.HANDLE]
_CreateFileW.restype = wintypes.HANDLE

_GetFileInformationByHandleEx = _k32.GetFileInformationByHandleEx
_GetFileInformationByHandleEx.argtypes = [wintypes.HANDLE, ctypes.c_int,
                                          ctypes.c_void_p, wintypes.DWORD]
_GetFileInformationByHandleEx.restype = wintypes.BOOL
_CloseHandle = _k32.CloseHandle
_CloseHandle.argtypes = [wintypes.HANDLE]

_GetCompressedFileSizeW = _k32.GetCompressedFileSizeW
_GetCompressedFileSizeW.argtypes = [wintypes.LPCWSTR, ctypes.POINTER(wintypes.DWORD)]
_GetCompressedFileSizeW.restype = wintypes.DWORD


def alloc_size(path, fallback=None):
    """真實佔用位元組：含簇對齊（鬆弛）與 NTFS 壓縮／稀疏。

    對目錄無效，呼叫端須先確認是普通檔案。拿不到時退回
    ``GetCompressedFileSizeW``（仍比 ``st_size`` 準），再不行才回 ``fallback``。
    """
    h = _CreateFileW(str(path), FILE_READ_ATTRIBUTES, FILE_SHARE_ALL, None,
                     OPEN_EXISTING, FILE_FLAG_BACKUP_SEMANTICS, None)
    if h not in INVALID_HANDLE:
        try:
            info = _FILE_STANDARD_INFO()
            if _GetFileInformationByHandleEx(h, FileStandardInfo,
                                             ctypes.byref(info),
                                             ctypes.sizeof(info)):
                return info.AllocationSize
        finally:
            _CloseHandle(h)

    hi = wintypes.DWORD(0)
    ctypes.set_last_error(0)
    lo = _GetCompressedFileSizeW(str(path), ctypes.byref(hi))
    if lo == 0xFFFFFFFF and ctypes.get_last_error():
        return fallback
    return (hi.value << 32) | lo


def _empty(mode='logical', logical=0):
    return {
        'mode': mode,
        'logical': int(logical),
        'dedup': int(logical),
        'dup': 0,
        'sparse': 0,
        'partial': 0,
        'releasable': int(logical),
        'files': 0,
        'multi_files': 0,
        'alloc_checked': 0,
        'sampled': 0,
        'truncated': False,
        'denied': 0,
        'seconds': 0.0,
    }


def probe_hardlinks(root, sample=160, budget_sec=2.0, alloc_over=64 * MB):
    """抽樣前 N 個檔案估硬連結比例，順帶查大檔的稀疏差。

    成本約 ``sample`` 次 ``os.stat``（毫秒級），用來決定值不值得全量精算。
    只取樣不遍歷完，所以拿不到總大小——總大小由呼叫端傳入。
    """
    t0 = time.monotonic()
    sampled = multi = 0
    sparse = 0
    alloc_checked = 0
    denied = 0
    stack = [root]
    while stack and sampled < sample:
        if time.monotonic() - t0 > budget_sec:
            break
        cur = stack.pop()
        try:
            it = os.scandir(cur)
        except OSError:
            denied += 1
            continue
        with it:
            for e in it:
                if sampled >= sample or time.monotonic() - t0 > budget_sec:
                    break
                try:
                    st = os.stat(e.path, follow_symlinks=False)
                except OSError:
                    denied += 1
                    continue
                if stat.S_ISDIR(st.st_mode):
                    if st.st_file_attributes & REPARSE_POINT:
                        continue
                    stack.append(e.path)
                    continue
                if st.st_file_attributes & REPARSE_POINT:
                    continue
                sampled += 1
                if st.st_nlink > 1:
                    multi += 1
                if st.st_size >= alloc_over:
                    alloc_checked += 1
                    a = alloc_size(e.path, st.st_size)
                    if a < st.st_size:
                        sparse += st.st_size - a
    return {
        'sampled': sampled,
        'multi': multi,
        'ratio': (multi / sampled) if sampled else 0.0,
        'sparse': sparse,
        'alloc_checked': alloc_checked,
        'denied': denied,
    }


def exact_measure(root, alloc_over=64 * MB, budget_sec=45.0):
    """全量精算：按 (dev, ino) 去重，並算出「刪了能還多少」。

    只在 ``probe_hardlinks`` 命中時才跑；遍歷本身是 ``os.stat`` 級成本，
    目錄大時會慢，靠 ``budget_sec`` 兜底（超時標 ``truncated``，值偏保守）。
    """
    t0 = time.monotonic()
    logical = files = multi_files = denied = alloc_checked = 0
    sparse = slack = 0
    truncated = False
    ino_bytes = {}
    ino_nlink = {}
    ino_count = {}
    stack = [root]
    while stack:
        if time.monotonic() - t0 > budget_sec:
            truncated = True
            break
        cur = stack.pop()
        try:
            it = os.scandir(cur)
        except OSError:
            denied += 1
            continue
        with it:
            for e in it:
                try:
                    st = os.stat(e.path, follow_symlinks=False)
                except OSError:
                    denied += 1
                    continue
                if stat.S_ISDIR(st.st_mode):
                    if st.st_file_attributes & REPARSE_POINT:
                        continue
                    stack.append(e.path)
                    continue
                if st.st_file_attributes & REPARSE_POINT:
                    # 符號連結本身不佔資料，目標由別的路徑計入
                    continue
                files += 1
                sz = st.st_size
                logical += sz
                if st.st_ino:
                    key = (st.st_dev, st.st_ino)
                else:
                    # 無 inode（部分網路盤／容器掛載）視為獨立實體，不去重
                    key = ('p', e.path.lower())
                ino_count[key] = ino_count.get(key, 0) + 1
                if key not in ino_bytes:
                    ino_bytes[key] = sz
                    ino_nlink[key] = st.st_nlink or 1
                    if st.st_nlink > 1:
                        multi_files += 1
                if sz >= alloc_over:
                    alloc_checked += 1
                    a = alloc_size(e.path, sz)
                    if a < sz:
                        sparse += sz - a
                    elif a > sz:
                        slack += a - sz

    dedup = sum(ino_bytes.values())
    # 有些連結落在 root 之外：刪掉 root 內這一份，資料塊仍被外面引用 → 不釋放
    partial = 0
    for key, cnt in ino_count.items():
        nl = ino_nlink.get(key, 1)
        if nl > 1 and cnt < nl:
            partial += ino_bytes[key]
    sparse = max(0, sparse)
    releasable = max(0, dedup - sparse - partial)
    return {
        'mode': 'exact',
        'logical': int(logical),
        'dedup': int(dedup),
        'dup': int(logical - dedup),
        'sparse': int(sparse),
        'slack': int(slack),
        'partial': int(partial),
        'releasable': int(releasable),
        'files': files,
        'multi_files': multi_files,
        'alloc_checked': alloc_checked,
        'sampled': files,
        'truncated': truncated,
        'denied': denied,
        'seconds': round(time.monotonic() - t0, 1),
    }


def calibrate(root, logical_bytes, sample=160, probe_budget=2.0,
              exact_budget=45.0, alloc_over=64 * MB, ratio_threshold=0.005):
    """先抽樣、命中才全量精算；不命中直接沿用邏輯大小（零成本）。

    ``ratio_threshold`` 預設 0.5%：低於此比例的硬連結對決策沒有影響，
    不值得為它多掃幾萬個檔案。
    """
    if not os.path.isdir(root):
        return _empty('logical', logical_bytes)
    p = probe_hardlinks(root, sample=sample, budget_sec=probe_budget,
                        alloc_over=alloc_over)
    if p['multi'] == 0 and p['sparse'] == 0:
        out = _empty('logical', logical_bytes)
        out.update({'sampled': p['sampled'], 'denied': p['denied'],
                    'alloc_checked': p['alloc_checked']})
        return out
    if p['multi'] and (p['ratio'] < ratio_threshold) and not p['sparse']:
        out = _empty('logical', logical_bytes)
        out.update({'sampled': p['sampled'], 'denied': p['denied'],
                    'alloc_checked': p['alloc_checked'],
                    'dup': 0, 'note': 'below_threshold'})
        return out
    r = exact_measure(root, alloc_over=alloc_over, budget_sec=exact_budget)
    if r['truncated']:
        # 超時不覆蓋既有口徑，只把已量到的重複量回報，避免低估
        r['logical'] = max(r['logical'], logical_bytes)
    return r


def human(result):
    """把結果壓成一行中文摘要，方便日誌與報告頁引用。"""
    d = result
    if d.get('mode') != 'exact':
        return '按路徑計 %.1f MB（抽樣 %d 檔，未見硬連結）' % (
            d['logical'] / MB, d.get('sampled', 0))
    bits = ['邏輯 %.1f MB' % (d['logical'] / MB)]
    if d['dup']:
        bits.append('硬連結重複 -%.1f MB' % (d['dup'] / MB))
    if d['sparse']:
        bits.append('稀疏／壓縮 -%.1f MB' % (d['sparse'] / MB))
    if d['partial']:
        bits.append('連結在外 -%.1f MB' % (d['partial'] / MB))
    bits.append('實際可釋放 %.1f MB' % (d['releasable'] / MB))
    return '，'.join(bits)
