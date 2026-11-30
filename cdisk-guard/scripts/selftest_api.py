#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""HTTP 整合測試：歷史頁、歷史 API、刪除風險預覽；不執行刪除。"""
import copy
import json
import os
import shutil
import sqlite3
import sys
import tempfile
import unittest
import urllib.error
import urllib.request
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, HERE)
import cdiskctl as C
import dg_common as COM


class ApiTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix='dg-api-', dir=os.environ.get('TEMP'))
        self.out = os.path.join(self.tmp, 'data')
        with open(os.path.join(ROOT, 'config.json'), encoding='utf-8') as f:
            self.cfg = json.load(f)
        self.cfg['paths']['output_dir'] = self.out
        self.cfg['drives'] = ['C:\\']
        self.cfg['monitor'] = {'drives': ['C:\\']}
        self.target = os.path.join(self.tmp, 'target')
        os.makedirs(self.target)
        with open(os.path.join(self.target, 'KEEP.txt'), 'w', encoding='utf-8') as f:
            f.write('keep')
        self.item = {
            'id': 'C-i001', 'drive': 'C:\\', 'letter': 'C', 'group': 'junk',
            'kind': 'temp', 'name': 'test', 'path': self.target,
            'bytes': 5, 'mb': 0.0, 'tier': 'A', 'note': '', 'denied': False,
            'locked': False, 'excluded': False, 'nested_in': None,
            'action': 'direct', 'selectable': True, 'default': True,
        }
        result = {
            'created': C.now_str(), 'started_at': C.now_str(),
            'finished_at': C.now_str(), 'status': 'EXECUTED',
            'requested': 1, 'target_count': 1, 'fully_removed': 1, 'partial': 0,
            'target_mb': 0.0, 'effective_mb': 0.0,
            'outcomes': [{'path': self.target, 'action': 'direct',
                          'before': True, 'after': False, 'satisfied': True,
                          'removed': 1, 'remaining': 0}],
            'backup': {'path': None, 'complete': True, 'safe_to_continue': True},
            'rejected': [], 'dry_run': False,
        }
        os.makedirs(self.out, exist_ok=True)
        with open(os.path.join(self.out, 'execution_result_C_test.json'),
                  'w', encoding='utf-8') as f:
            json.dump(result, f, ensure_ascii=False)
        self.srv = C.GuardServer(self.cfg, open_browser=False)
        self.srv.start()

    def tearDown(self):
        self.srv.close()
        # 不用 shutil.rmtree：它會被篩選器導向回收筒，空間不釋放
        COM.rm_tree_direct(self.tmp)

    def _get(self, path):
        with urllib.request.urlopen(self.srv.url + path.lstrip('/'), timeout=5) as r:
            return r.read().decode('utf-8')

    def _post(self, path, body):
        req = urllib.request.Request(
            self.srv.url + path.lstrip('/'),
            data=json.dumps(body).encode('utf-8'),
            headers={'Content-Type': 'application/json'})
        with urllib.request.urlopen(req, timeout=5) as r:
            return json.loads(r.read().decode('utf-8'))

    def test_history_page_and_api(self):
        html = self._get('/history')
        self.assertIn(self.srv.token, html)
        self.assertNotIn('__TOKEN__', html)
        listing = json.loads(self._get('/api/history'))
        self.assertFalse(listing['degraded'])
        self.assertGreaterEqual(listing['total'], 1)
        run_id = listing['runs'][0]['run_id']
        detail = json.loads(self._get('/api/history/' + run_id))
        self.assertEqual(detail['run']['run_id'], run_id)
        self.assertTrue(any(x['path'] == self.target for x in detail['items']))

    def test_history_filters_and_degraded_shape(self):
        listing = json.loads(self._get('/api/history?status=EXECUTED&page=1'))
        self.assertEqual(listing['page'], 1)
        self.assertGreaterEqual(listing['total'], 1)
        with self.assertRaises(urllib.error.HTTPError) as ctx:
            self._get('/api/history?status=INVALID')
        self.assertEqual(ctx.exception.code, 400)

    def test_corrupt_history_db_rebuilds(self):
        db_path = os.path.join(self.out, 'history.db')
        with open(db_path, 'wb') as f:
            f.write(b'not a sqlite database')
        listing = json.loads(self._get('/api/history'))
        self.assertFalse(listing['degraded'])
        self.assertGreaterEqual(listing['total'], 1)
        self.assertTrue(any(name.startswith('history.db.corrupt.')
                            for name in os.listdir(self.out)))

    def test_history_degraded_when_store_unavailable(self):
        with mock.patch.object(self.srv, '_get_history',
                               side_effect=sqlite3.DatabaseError('forced failure')):
            listing = json.loads(self._get('/api/history'))
        self.assertTrue(listing['degraded'])
        self.assertEqual(listing['runs'], [])
        self.assertIn('forced failure', listing['error'])

    def test_delete_preview_ready_and_no_side_effect(self):
        scan = {'created': C.now_str(), 'drive': 'C:\\', 'agg': {}, 'big': [],
                'users_found': [], 'junk_paths': {}, 'appdata_paths': {},
                'temp_paths': {}, 'files_seen': 0, 'dirs_seen': 0,
                'truncated': False, 'elapsed_sec': 0.0,
                'disk': C.disk_info('C:\\')}
        self.srv.scans = [scan]
        with mock.patch.object(C, 'build_items', return_value=[self.item]):
            res = self._post('/api/delete/preview', {
                'token': self.srv.token, 'paths': [self.target]})
        self.assertEqual(res['status'], 'READY')
        self.assertEqual(res['risk_level'], 'LOW')
        self.assertEqual(res['target_count'], 1)
        self.assertIn('backup_plan', res)
        self.assertFalse(res['backup_plan']['default_enabled'])
        self.assertTrue(os.path.exists(os.path.join(self.target, 'KEEP.txt')))

    def _delete_via_api(self, backup_enabled):
        scan = {'created': C.now_str(), 'drive': 'C:\\', 'agg': {}, 'big': [],
                'users_found': [], 'junk_paths': {}, 'appdata_paths': {},
                'temp_paths': {}, 'files_seen': 1, 'dirs_seen': 1,
                'truncated': False, 'elapsed_sec': 0.0,
                'disk': C.disk_info('C:\\')}
        self.srv.scans = [scan]
        with mock.patch.object(C, 'build_items', return_value=[self.item]), \
                mock.patch.object(C, 'recycle_bin_residual', return_value=[]):
            return self._post('/api/delete', {
                'token': self.srv.token, 'confirm': True,
                'paths': [self.target], 'backup_enabled': backup_enabled})

    def test_delete_api_requires_medium_phrase(self):
        self.item['tier'] = 'B'
        scan = {'created': C.now_str(), 'drive': 'C:\\', 'agg': {}, 'big': [],
                'users_found': [], 'junk_paths': {}, 'appdata_paths': {},
                'temp_paths': {}, 'files_seen': 1, 'dirs_seen': 1,
                'truncated': False, 'elapsed_sec': 0.0,
                'disk': C.disk_info('C:\\')}
        self.srv.scans = [scan]
        with mock.patch.object(C, 'build_items', return_value=[self.item]), \
                mock.patch.object(C, 'recycle_bin_residual', return_value=[]):
            with self.assertRaises(urllib.error.HTTPError) as ctx:
                self._post('/api/delete', {
                    'token': self.srv.token, 'confirm': True,
                    'paths': [self.target], 'backup_enabled': False,
                    'confirmation_phrase': 'wrong'})
            self.assertEqual(ctx.exception.code, 400)
            self.assertTrue(os.path.exists(self.target))
            res = self._post('/api/delete', {
                'token': self.srv.token, 'confirm': True,
                'paths': [self.target], 'backup_enabled': False,
                'confirmation_phrase': '确认清理'})
        self.assertEqual(res['status'], 'EXECUTED')

    def test_delete_api_default_backup_off(self):
        res = self._delete_via_api(False)
        self.assertEqual(res['status'], 'EXECUTED')
        self.assertEqual(res['backup_status'], 'NOT_REQUESTED')
        self.assertFalse(res['backup_enabled'])
        self.assertFalse(os.path.exists(self.target))

    def test_delete_api_explicit_backup_on(self):
        res = self._delete_via_api(True)
        self.assertEqual(res['status'], 'EXECUTED')
        self.assertEqual(res['backup_status'], 'COMPLETE')
        self.assertTrue(res['backup_enabled'])
        self.assertTrue(os.path.exists(res['backups'][0]))
        self.assertFalse(os.path.exists(self.target))

    def test_preview_requires_token_and_paths(self):
        with self.assertRaises(urllib.error.HTTPError) as ctx:
            self._post('/api/delete/preview', {'paths': [self.target]})
        self.assertEqual(ctx.exception.code, 403)
        with self.assertRaises(urllib.error.HTTPError) as ctx:
            self._post('/api/delete/preview', {'token': self.srv.token, 'paths': []})
        self.assertEqual(ctx.exception.code, 400)


if __name__ == '__main__':
    unittest.main(verbosity=2)
