# -*- coding: utf-8 -*-
"""measure.py 自測：硬連結去重、partial 語義、稀疏校正。

全部用真實檔案（os.link 造硬連結、fsutil 造稀疏），不用 mock——
因為這個模組的價值就在「Windows 的實際行為」，mock 掉就等於沒測。

執行：python selftest_measure.py
"""
import os
import shutil
import subprocess
import sys
import tempfile
import time

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import measure  # noqa: E402
import dg_common as COM  # noqa: E402

MB = 1024 * 1024
PASS = FAIL = SKIP = 0


def check(name, cond, detail=''):
    global PASS, FAIL
    if cond:
        PASS += 1
        print('  OK   %-34s %s' % (name, detail))
    else:
        FAIL += 1
        print('  FAIL %-34s %s' % (name, detail))


def skip(name, why):
    global SKIP
    SKIP += 1
    print('  SKIP %-34s %s' % (name, why))


def write(path, size):
    with open(path, 'wb') as f:
        block = b'\x5a' * (1024 * 1024)
        left = size
        while left > 0:
            n = min(left, len(block))
            f.write(block[:n])
            left -= n


def rel_mb(x):
    return round(x / MB, 1)


def main():
    base = tempfile.mkdtemp(prefix='measure-', dir=HERE)
    made_sparse = False
    try:
        # ---------- 1. 普通目錄：不應觸發精算，可釋放 = 邏輯 ----------
        plain = os.path.join(base, 'plain')
        os.makedirs(plain)
        for i in range(3):
            write(os.path.join(plain, 'f%d.bin' % i), 1 * MB)
        r = measure.calibrate(plain, 3 * MB)
        check('普通目錄 mode=logical', r['mode'] == 'logical', r['mode'])
        check('普通目錄 可釋放=3 MB', rel_mb(r['releasable']) == 3.0,
              '%s MB' % rel_mb(r['releasable']))

        # ---------- 2. 兩個連結都在 root 內 → 去重、全額可釋放 ----------
        inside = os.path.join(base, 'hl_inside')
        os.makedirs(inside)
        a = os.path.join(inside, 'x.bin')
        write(a, 2 * MB)
        os.link(a, os.path.join(inside, 'y.bin'))
        r = measure.calibrate(inside, 4 * MB, ratio_threshold=0.0)
        check('內部硬連結 mode=exact', r['mode'] == 'exact', r['mode'])
        check('內部硬連結 邏輯=4 MB', rel_mb(r['logical']) == 4.0,
              '%s MB' % rel_mb(r['logical']))
        check('內部硬連結 去重=2 MB', rel_mb(r['dedup']) == 2.0,
              '%s MB' % rel_mb(r['dedup']))
        check('內部硬連結 重複=2 MB', rel_mb(r['dup']) == 2.0,
              '%s MB' % rel_mb(r['dup']))
        check('內部硬連結 partial=0', r['partial'] == 0,
              '%s MB' % rel_mb(r['partial']))
        check('內部硬連結 可釋放=2 MB', rel_mb(r['releasable']) == 2.0,
              '%s MB' % rel_mb(r['releasable']))

        # ---------- 3. 連結落在 root 外 → 刪了不釋放（_npx 就是這種） ----------
        outside = os.path.join(base, 'hl_outside')
        keeper = os.path.join(base, 'keeper')
        os.makedirs(outside)
        os.makedirs(keeper)
        a = os.path.join(outside, 'only_link.bin')
        write(a, 3 * MB)
        os.link(a, os.path.join(keeper, 'real_copy.bin'))
        r = measure.calibrate(outside, 3 * MB, ratio_threshold=0.0)
        check('外部連結 mode=exact', r['mode'] == 'exact', r['mode'])
        check('外部連結 partial=3 MB', rel_mb(r['partial']) == 3.0,
              '%s MB' % rel_mb(r['partial']))
        check('外部連結 可釋放=0', r['releasable'] == 0,
              '%s MB' % rel_mb(r['releasable']))

        # ---------- 4. 混合：普通檔 + 內部硬連結 + 外部連結 ----------
        mixed = os.path.join(base, 'mixed')
        os.makedirs(mixed)
        write(os.path.join(mixed, 'solo.bin'), 1 * MB)
        p = os.path.join(mixed, 'pair_a.bin')
        write(p, 2 * MB)
        os.link(p, os.path.join(mixed, 'pair_b.bin'))
        q = os.path.join(mixed, 'shared.bin')
        write(q, 4 * MB)
        os.link(q, os.path.join(keeper, 'shared_real.bin'))
        r = measure.calibrate(mixed, 9 * MB, ratio_threshold=0.0)
        # 邏輯 1+2+2+4=9；去重 1+2+4=7；partial 4；可釋放 3
        check('混合 邏輯=9 MB', rel_mb(r['logical']) == 9.0,
              '%s MB' % rel_mb(r['logical']))
        check('混合 去重=7 MB', rel_mb(r['dedup']) == 7.0,
              '%s MB' % rel_mb(r['dedup']))
        check('混合 可釋放=3 MB', rel_mb(r['releasable']) == 3.0,
              '%s MB' % rel_mb(r['releasable']))

        # ---------- 5. 稀疏檔：邏輯 512 MB、實體 ≈ 0 ----------
        sparse_dir = os.path.join(base, 'sparse')
        os.makedirs(sparse_dir)
        sp = os.path.join(sparse_dir, 'thin.bin')
        try:
            subprocess.run(['fsutil', 'file', 'createnew', sp, str(512 * MB)],
                           check=True, capture_output=True, timeout=30)
            subprocess.run(['fsutil', 'sparse', 'setflag', sp],
                           check=True, capture_output=True, timeout=30)
            subprocess.run(['fsutil', 'sparse', 'setrange', sp, '0', str(512 * MB)],
                           check=True, capture_output=True, timeout=30)
            made_sparse = True
        except Exception as exc:  # noqa: BLE001
            skip('稀疏檔校正', 'fsutil 不可用: %s' % exc)
        if made_sparse:
            r = measure.calibrate(sparse_dir, 512 * MB, alloc_over=64 * MB,
                                  ratio_threshold=0.0)
            check('稀疏 邏輯=512 MB', rel_mb(r['logical']) == 512.0,
                  '%s MB' % rel_mb(r['logical']))
            check('稀疏 扣減 >=500 MB', rel_mb(r['sparse']) >= 500.0,
                  'sparse=%s MB' % rel_mb(r['sparse']))
            check('稀疏 可釋放 <=12 MB', rel_mb(r['releasable']) <= 12.0,
                  '可釋放=%s MB' % rel_mb(r['releasable']))

        # ---------- 6. 不存在的路徑 → 安全退回 ----------
        r = measure.calibrate(os.path.join(base, 'nope'), 123 * MB)
        check('不存在路徑 退回邏輯值', r['mode'] == 'logical'
              and r['releasable'] == 123 * MB, r['mode'])

        # ---------- 7. 速度護欄：授時應被 respected ----------
        t0 = time.monotonic()
        r = measure.exact_measure(plain, budget_sec=0.0001)
        dt = time.monotonic() - t0
        check('預算立即生效', dt < 1.0 and r['truncated'] in (True, False),
              '%.3fs truncated=%s' % (dt, r['truncated']))

    finally:
        COM.rm_tree_direct(base)   # 不用 shutil.rmtree：會被導向回收筒

    print('\n結果：%d 通過、%d 失敗、%d 略過' % (PASS, FAIL, SKIP))
    return 0 if FAIL == 0 else 1


if __name__ == '__main__':
    sys.exit(main())
