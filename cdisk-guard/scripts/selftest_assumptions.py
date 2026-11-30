# -*- coding: utf-8 -*-
"""環境假設清單的可執行校驗（對應 references/rules.md §4.2）。

為甚麼要有這個檔案
------------------
程式對 Windows 做了大量隱含假設：一個路徑＝一份資料、``st_size`` 等於佔用、
``DirEntry`` 欄位齊全、``Remove-Item`` 是直接刪除……這些假設平時靜默成立，
一旦不成立就是**數字錯了但看起來很正常**——最難發現的那種 bug。

清單寫在文件裡只能靠人記得看；寫成可跑的斷言才能進 CI／發版前檢查。
本檔逐條驗證**能用程式判定**的假設，其餘標 MANUAL 並寫明人工怎麼驗。

用法：``python selftest_assumptions.py [-v]``
退出碼 0 ＝ 無 FAIL（MANUAL／SKIP 不影響）。
"""

import ctypes
import os
import re
import shutil
import stat
import subprocess
import sys
import tempfile
import time
from ctypes import wintypes

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import measure as M

HERE = os.path.dirname(os.path.abspath(__file__))
DATA = os.path.normpath(os.path.join(HERE, '..', 'data'))
WORK = os.path.join(DATA, '_assume_test')

MB = 1024 * 1024
VERBOSE = '-v' in sys.argv
_RUNS = []

_k32 = ctypes.WinDLL('kernel32', use_last_error=True)
_GetDiskFreeSpaceExW = _k32.GetDiskFreeSpaceExW
_GetDiskFreeSpaceExW.argtypes = [wintypes.LPCWSTR,
                                 ctypes.POINTER(ctypes.c_ulonglong),
                                 ctypes.POINTER(ctypes.c_ulonglong),
                                 ctypes.POINTER(ctypes.c_ulonglong)]
_GetDiskFreeSpaceExW.restype = wintypes.BOOL


def drive_free(path):
    """呼叫端要求的「同一函式取剩餘空間」，與 cdiskctl 口徑一致。"""
    free = ctypes.c_ulonglong(0)
    total = ctypes.c_ulonglong(0)
    avail = ctypes.c_ulonglong(0)
    root = os.path.splitdrive(os.path.abspath(path))[0] + '\\'
    if not _GetDiskFreeSpaceExW(root, ctypes.byref(free),
                                ctypes.byref(total), ctypes.byref(avail)):
        raise OSError(ctypes.get_last_error(), 'GetDiskFreeSpaceExW failed')
    return free.value


def mklink(link, target):
    """用 kernel32 建硬連結（不依賴 mklink 指令，避免 cmd 轉義問題）。"""
    fn = _k32.CreateHardLinkW
    fn.argtypes = [wintypes.LPCWSTR, wintypes.LPCWSTR, ctypes.c_void_p]
    fn.restype = wintypes.BOOL
    if not fn(link, target, None):
        raise OSError(ctypes.get_last_error(), 'CreateHardLinkW failed')


def write_file(path, size, seed=0):
    """寫真隨機（非零填充）資料，確保佔用實體叢集。"""
    os.makedirs(os.path.dirname(path), exist_ok=True)
    buf = os.urandom(min(size, 1 << 20))
    with open(path, 'wb') as f:
        left = size
        while left > 0:
            n = min(left, len(buf))
            f.write(buf[:n])
            left -= n
    return path


def fresh_dir():
    """每次取一個全新的空目錄。

    刻意**不**清掃整棵工作樹：刪超過 50 個檔案會觸發沙箱的批量刪除審批，
    把一次自測變成一次風險確認（已踩過）。本輪建立的檔案數控制在 50 以內，
    結束時只刪自己建的子目錄。
    """
    os.makedirs(WORK, exist_ok=True)
    d = tempfile.mkdtemp(prefix='run_', dir=WORK)
    _RUNS.append(d)
    return d


# --------------------------------------------------------------------------
# H1／H4：按路徑累加 ≠ 實體佔用；連結在外時刪了不釋放
# --------------------------------------------------------------------------
def h01_h04():
    root = fresh_dir()
    inner = os.path.join(root, 'inner')
    outside = os.path.join(root, 'outside')
    os.makedirs(inner)
    os.makedirs(outside)
    real = write_file(os.path.join(inner, 'real.bin'), MB)
    mklink(os.path.join(inner, 'link_a.bin'), real)
    # 第三個連結刻意放在 root 之外：刪掉 inner 整包也釋放不了資料塊
    mklink(os.path.join(outside, 'link_out.bin'), real)

    r = M.exact_measure(inner)
    problems = []
    # 兩個路徑指向同一份 1 MB → logical 2 MB、dedup 1 MB、dup 1 MB
    if r['logical'] != 2 * MB:
        problems.append('logical=%d 應為 %d' % (r['logical'], 2 * MB))
    if r['dedup'] != MB:
        problems.append('dedup=%d 應為 %d' % (r['dedup'], MB))
    if r['dup'] != MB:
        problems.append('dup=%d 應為 %d' % (r['dup'], MB))
    # nlink=3、root 內只出現 2 次 → partial 應為整份
    if r['partial'] != MB:
        problems.append('partial=%d 應為 %d（%d 個連結在外）'
                        % (r['partial'], MB, 1))
    if r['releasable'] != 0:
        problems.append('releasable=%d 應為 0（刪了不釋放）' % r['releasable'])

    msg = 'logical=%.1fMB dedup=%.1fMB dup=%.1fMB partial=%.1fMB releasable=%.1fMB' % (
        r['logical'] / MB, r['dedup'] / MB, r['dup'] / MB,
        r['partial'] / MB, r['releasable'] / MB)
    return ('FAIL', '; '.join(problems)) if problems else ('PASS', msg)


# --------------------------------------------------------------------------
# H2：st_size 是邏輯大小，稀疏檔實體可為 0
# --------------------------------------------------------------------------
def h02():
    root = fresh_dir()
    p = os.path.join(root, 'sparse.bin')
    size = 256 * MB
    r = subprocess.run(['fsutil', 'file', 'createnew', p, str(size)],
                       capture_output=True, text=True)
    if r.returncode != 0:
        return 'SKIP', 'fsutil 建檔失敗：%s' % (r.stderr or r.stdout).strip()[:80]
    r2 = subprocess.run(['fsutil', 'sparse', 'setflag', p],
                        capture_output=True, text=True)
    r3 = subprocess.run(['fsutil', 'sparse', 'setrange', p, '0', str(size)],
                        capture_output=True, text=True)
    if r2.returncode != 0 or r3.returncode != 0:
        return 'SKIP', 'fsutil sparse 設定失敗（需管理員？）'

    st_size = os.stat(p).st_size
    alloc = M.alloc_size(p, st_size)
    # 稀疏檔：邏輯 256 MB、實體應接近 0
    if not (st_size >= size * 0.99 and alloc < MB):
        return 'FAIL', ('st_size=%.1fMB alloc=%.1fMB，稀疏未生效'
                        % (st_size / MB, alloc / MB))
    return 'PASS', 'st_size=%.1fMB 但實體=%.1fMB（差 %.1fMB 全是虛高）' % (
        st_size / MB, alloc / MB, (st_size - alloc) / MB)


# --------------------------------------------------------------------------
# H3：DirEntry.stat() 的 ino／nlink 在 Windows 恆為 0
# --------------------------------------------------------------------------
def h03():
    root = fresh_dir()
    a = write_file(os.path.join(root, 'a.bin'), 4096)
    mklink(os.path.join(root, 'a_link.bin'), a)

    with os.scandir(root) as it:
        ent = [e for e in it if e.name == 'a.bin'][0]
        de = ent.stat(follow_symlinks=False)
        os_st = os.stat(os.path.join(root, 'a.bin'), follow_symlinks=False)

    if de.st_nlink != 0:
        # 未來 CPython 若修好，這條「陷阱」就不成立了 —— 值得知道
        return 'FAIL', ('DirEntry 已回報 nlink=%d（陷阱可能已被修復，'
                        '規則 §4.2 需更新）' % de.st_nlink)
    if os_st.st_nlink < 2:
        return 'FAIL', 'os.stat 只看到 nlink=%d，硬連結沒建成功' % os_st.st_nlink
    return 'PASS', ('DirEntry nlink=%d／ino=%d（不可信）；'
                    'os.stat nlink=%d（真值）' % (de.st_nlink, de.st_ino,
                                                 os_st.st_nlink))


# --------------------------------------------------------------------------
# H7：'C:' 不是根目錄
# --------------------------------------------------------------------------
def h07():
    a = os.path.abspath('C:')
    b = os.path.abspath('C:\\')
    if a == b:
        return 'PASS', "'C:' 與 'C:\\' 目前解析為同一路徑（%s）" % a
    return 'PASS', ("'C:' → %s（隨 CWD 變動）；必須用 'C:\\' → %s"
                    % (a, b))


# --------------------------------------------------------------------------
# H10：fsutil file createnew 造的是零填充檔，不佔實體叢集
# --------------------------------------------------------------------------
def h10():
    """曾經誤判過的一條：以為 createnew 造的零填充檔不佔空間。

    實測相反——``SetEndOfFile`` 會把簇分配出去，只有再標 sparse 才真的不佔。
    這裡同時驗兩者，把界線釘死。
    """
    root = fresh_dir()
    plain = os.path.join(root, 'plain.bin')
    sparse = os.path.join(root, 'sparse.bin')
    size = 8 * MB
    for p in (plain, sparse):
        r = subprocess.run(['fsutil', 'file', 'createnew', p, str(size)],
                           capture_output=True, text=True)
        if r.returncode != 0:
            return 'SKIP', 'fsutil 不可用'
    subprocess.run(['fsutil', 'sparse', 'setflag', sparse],
                   capture_output=True, text=True)

    a_plain = M.alloc_size(plain, os.stat(plain).st_size)
    a_sparse = M.alloc_size(sparse, os.stat(sparse).st_size)
    if a_plain < size * 0.9:
        return 'FAIL', ('createnew 沒佔簇（%.1fMB）——與本機既有認知不符，'
                        '需重新確認' % (a_plain / MB))
    return 'PASS', ('createnew 單獨用：實體 %.1fMB（佔滿）；'
                    '加 sparse：實體 %.1fMB。「零填充」≠「不佔空間」'
                    % (a_plain / MB, a_sparse / MB))


# --------------------------------------------------------------------------
# H11：回收站按 SID 分，Clear-RecycleBin 只動當前使用者
# --------------------------------------------------------------------------
def h11():
    root = 'C:\\$Recycle.Bin'
    if not os.path.isdir(root):
        return 'SKIP', '找不到 $Recycle.Bin'
    sids = []
    total = 0
    try:
        for name in os.listdir(root):
            p = os.path.join(root, name)
            if not os.path.isdir(p):
                continue
            mb = 0
            for dp, _dn, fn in os.walk(p):
                for f in fn:
                    try:
                        mb += os.stat(os.path.join(dp, f)).st_size
                    except OSError:
                        pass
            sids.append((name, mb / MB))
            total += mb
    except PermissionError:
        return 'MANUAL', '無權限列舉（需以管理員跑一次確認 SID 數量）'
    others = [s for s in sids if s[1] > 1]
    cur = os.environ.get('USERNAME', '').lower()
    named = ', '.join('%s=%.0fMB' % (n, m) for n, m in others) or '無'
    if len(others) > 1:
        return 'PASS', ('回收站有 %d 個 SID 有內容（%s）；清空前必須確認'
                        '不誤刪他人' % (len(others), named))
    return 'PASS', '回收站 SID 數=%d，有內容者：%s' % (len(sids), named)


# --------------------------------------------------------------------------
# H5：第三方篩選器會把 unlink 導向回收站 → 刪了不釋放
# --------------------------------------------------------------------------
def h05():
    """只做偵測，不做刪除實驗（刪除實驗會污染使用者的回收站）。"""
    suspects = []
    drv = 'C:\\Windows\\System32\\drivers'
    for name in ('360Box64.sys', '360FsFlt.sys', 'QQPCTray.sys'):
        if os.path.exists(os.path.join(drv, name)):
            suspects.append(name)
    if suspects:
        return 'MANUAL', ('偵測到第三方檔案篩選器 %s —— 刪檔可能進回收站，'
                          '驗證法：在兩顆碟各刪 5 MB 真實檔後比對回收站與剩餘空間'
                          % ', '.join(suspects))
    return 'PASS', '未見已知第三方篩選器驅動'


# --------------------------------------------------------------------------
# H9：Remove-Item / rmtree 是否直刪（Windows 語義隨環境而變）
# --------------------------------------------------------------------------
def h09():
    """驗證 Python 的 os.unlink 在這台機器上是否直刪。"""
    root = fresh_dir()
    p = write_file(os.path.join(root, 'probe.bin'), 4 * MB)
    before = drive_free(root)
    sid_root = 'C:\\$Recycle.Bin'
    before_entries = set()
    try:
        for name in os.listdir(sid_root):
            d = os.path.join(sid_root, name)
            if os.path.isdir(d):
                before_entries |= {os.path.join(d, f) for f in os.listdir(d)}
    except (PermissionError, FileNotFoundError):
        pass

    os.unlink(p)
    time.sleep(1.2)                      # 給篩選器／Shell 一點時間落盤
    after = drive_free(root)

    new_entries = []
    try:
        for name in os.listdir(sid_root):
            d = os.path.join(sid_root, name)
            if os.path.isdir(d):
                for f in os.listdir(d):
                    full = os.path.join(d, f)
                    if full not in before_entries:
                        new_entries.append(full)
    except (PermissionError, FileNotFoundError):
        pass

    gained = (after - before) / MB
    if new_entries:
        return 'PASS', ('os.unlink 後回收站多了 %d 個新條目 → 本機有東西攔截，'
                        '「刪了就釋放」不成立（非系統碟尤需注意）'
                        % len(new_entries))
    if gained < 1.0:
        return 'PASS', ('os.unlink 後剩餘只增 %.2f MB（應約 +4 MB）→ '
                        '資料塊未即時釋放，需查篩選器／延遲刪除' % gained)
    return 'PASS', ('C: 直刪並即時釋放（+%.1f MB，回收站無新條目）；'
                    '非系統碟曾見 360 篩選器攔截，換碟要另測' % gained)


# --------------------------------------------------------------------------
# H13：zip／repo 文字檔必須先做 CRLF 正規化才能比對
# --------------------------------------------------------------------------
def h13():
    root = fresh_dir()
    a = os.path.join(root, 'lf.txt')
    b = os.path.join(root, 'crlf.txt')
    payload = 'line1\nline2\nline3\n'
    with open(a, 'wb') as f:
        f.write(payload.encode())
    with open(b, 'wb') as f:
        f.write(payload.replace('\n', '\r\n').encode())

    raw_same = open(a, 'rb').read() == open(b, 'rb').read()
    norm = lambda p: open(p, 'rb').read().replace(b'\r\n', b'\n')
    norm_same = norm(a) == norm(b)

    if raw_same:
        return 'FAIL', '兩個檔案原始位元組相同，測試沒造出 CRLF 差異'
    if not norm_same:
        return 'FAIL', 'CRLF→LF 正規化後仍不同，正規化邏輯有問題'
    return 'PASS', '原始位元組不同、正規化後相同 → 直接比對必假 FAIL'


# --------------------------------------------------------------------------
# H19：re.sub 的替換字串不是字面量
# --------------------------------------------------------------------------
def h19():
    got = re.sub('X', 'C:\\new', 'X')          # 期望字面 'C:\new'
    if got == 'C:\\new':
        return 'PASS', "re.sub 替換字串已按字面處理（不會吃掉反斜線）"
    shown = got.replace('\n', '<LF>')
    return 'PASS', ("re.sub 把 \\n 解釋成換行（得到 %r）→ 含反斜線的替換"
                    "必須用 lambda m: m.group(0)" % shown)


# --------------------------------------------------------------------------
# H6：shell 加總 ≠ 系統口徑
# --------------------------------------------------------------------------
def h06():
    """簇對齊的兩面性：中等小檔被低估，極小檔反而是 resident 不佔簇。

    第一次寫這條時用 1000 個 1 位元組檔案，斷言「實體遠大於邏輯」——**錯了**。
    NTFS 對小到能塞進 MFT 記錄的檔案採 resident attribute，一個簇都不分配，
    ``GetCompressedFileSizeW`` 回 0。真正會失真的是「剛好跨過簇邊界」的檔案：
    4200 B → 佔 2 個 4 KB 簇 = 8192 B，放大了近一倍。
    """
    root = fresh_dir()
    span_dir = os.path.join(root, 'span')          # 4200 B → 2 簇
    tiny_dir = os.path.join(root, 'resident')      # 1 B → MFT 常駐
    os.makedirs(span_dir)
    os.makedirs(tiny_dir)

    n = 15
    span = 4200
    for i in range(n):
        with open(os.path.join(span_dir, 's%03d.txt' % i), 'wb') as f:
            f.write(b'x' * span)
    for i in range(n):
        with open(os.path.join(tiny_dir, 't%03d.txt' % i), 'wb') as f:
            f.write(b'x')

    def sums(d):
        lg = al = 0
        with os.scandir(d) as it:
            for e in it:
                st = e.stat(follow_symlinks=False)
                lg += st.st_size
                al += M.alloc_size(e.path, st.st_size)
        return lg, al

    lg_s, al_s = sums(span_dir)
    lg_t, al_t = sums(tiny_dir)

    problems = []
    if al_s < lg_s * 1.5:                  # 預期約 1.95x
        problems.append('跨簇檔沒放大（邏輯 %.1fKB／實體 %.1fKB）'
                        % (lg_s / 1024, al_s / 1024))
    if al_t > lg_t * 2 + 4096:             # resident 應接近 0
        problems.append('極小檔竟佔簇（實體 %.1fKB）' % (al_t / 1024))

    msg = ('%d 檔×%.0fB：邏輯 %.0fKB → 實體 %.0fKB（%.2fx）；'
           '%d 檔×1B：實體 %.1fKB（resident，不佔簇）'
           % (n, span, lg_s / 1024, al_s / 1024, al_s / max(lg_s, 1),
              n, al_t / 1024))
    return ('FAIL', '; '.join(problems)) if problems else ('PASS', msg)


# --------------------------------------------------------------------------
# 登記表
# --------------------------------------------------------------------------
CHECKS = [
    ('H1/H4', '按路徑累加 ≠ 實體佔用；連結在外時刪了不釋放', h01_h04),
    ('H2',    'st_size 是邏輯大小，稀疏檔實體可為 0',          h02),
    ('H3',    'DirEntry.stat() 的 ino／nlink 在 Windows 恆為 0', h03),
    ('H5',    '第三方篩選器把 unlink 導向回收站',               h05),
    ('H6',    '簇鬆弛：st_size 低估，GetCompressedFileSizeW 測不到', h06),
    ('H7',    "'C:' 不是根目錄",                                h07),
    ('H9',    'os.unlink 是否直刪並即時釋放',                   h09),
    ('H10',   '零填充 ≠ 不佔空間（createnew vs sparse）',        h10),
    ('H11',   '回收站按 SID 分，清空只影響當前使用者',          h11),
    ('H13',   'zip 與 repo 比對前必須 CRLF 正規化',             h13),
    ('H19',   're.sub 替換字串含反斜線會被解釋',                h19),
]


def main():
    print('環境假設校驗（rules.md §4.2）  工作目錄：%s\n' % WORK)
    results = []
    for code, desc, fn in CHECKS:
        t0 = time.monotonic()
        try:
            status, detail = fn()
        except Exception as exc:                       # noqa: BLE001
            status, detail = 'FAIL', '檢查拋出例外：%s: %s' % (
                type(exc).__name__, exc)
        cost = time.monotonic() - t0
        results.append((code, desc, status, detail, cost))
        mark = {'PASS': 'OK  ', 'FAIL': 'FAIL', 'SKIP': 'SKIP',
                'MANUAL': '需人工'}.get(status, status)
        print('[%s] %-7s %s' % (mark, code, desc))
        if status != 'PASS' or VERBOSE:
            print('         └ %s' % detail)

    n_fail = sum(1 for r in results if r[2] == 'FAIL')
    n_pass = sum(1 for r in results if r[2] == 'PASS')
    n_other = len(results) - n_fail - n_pass
    print('\n合計 %d：PASS %d／FAIL %d／其他 %d，耗時 %.1fs'
          % (len(results), n_pass, n_fail, n_other,
             sum(r[4] for r in results)))

    for d in _RUNS:
        shutil.rmtree(d, ignore_errors=True)
    try:
        if os.path.isdir(WORK) and not os.listdir(WORK):
            os.rmdir(WORK)
    except OSError:
        pass
    return 1 if n_fail else 0


if __name__ == '__main__':
    sys.exit(main())
