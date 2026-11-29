#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""HistoryStore 隔离回归测试；所有来源与数据库都位于临时目录。"""
import json
import os
import sqlite3
import sys
import tempfile
import unittest
import zipfile

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
from history_store import HistoryStore, MB


class HistoryStoreTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix='dg-history-',
                                                dir=os.environ.get('TEMP'))
        self.addCleanup(self.temp.cleanup)
        self.data_dir = self.temp.name
        self.store = HistoryStore(self.data_dir)
        self.addCleanup(self.store.close)

    # -------------------------------------------------------------- helpers

    def _write_json(self, name, data):
        path = os.path.join(self.data_dir, name)
        with open(path, 'w', encoding='utf-8') as stream:
            json.dump(data, stream, ensure_ascii=False, indent=2)
        return path

    def _write_journal(self, name, rows):
        path = os.path.join(self.data_dir, name)
        with open(path, 'w', encoding='utf-8') as stream:
            for row in rows:
                stream.write(json.dumps(row, ensure_ascii=False) + '\n')
        return path

    def _write_zip(self, name, members=None):
        backup_dir = os.path.join(self.data_dir, 'backups')
        os.makedirs(backup_dir, exist_ok=True)
        path = os.path.join(backup_dir, name)
        with zipfile.ZipFile(path, 'w', zipfile.ZIP_DEFLATED) as archive:
            for member, content in (members or {'target_0000/a.txt': b'abc'}).items():
                archive.writestr(member, content)
        return path

    def _execution_pair(self, stamp, drive='C', status='EXECUTED',
                        targets=None, outcomes=None, backup=None,
                        started='2026-01-01 12:00:00',
                        finished='2026-01-01 12:01:00', **extra):
        drive = drive.rstrip('\\')
        if not drive.endswith(':'):
            drive += ':'
        drive += '\\'
        if targets is None:
            targets = [{'path': '%scache\\%s' % (drive, stamp),
                        'bytes': 1234, 'tier': 'A', 'action': 'direct'}]
        if outcomes is None:
            outcomes = [{'path': row['path'], 'action': row.get('action', 'direct'),
                         'before': True, 'after': False, 'satisfied': True,
                         'removed': 1, 'remaining': 0, 'errors': 0}
                        for row in targets]
        manifest_path = os.path.join(
            self.data_dir, 'execution_manifest_%s_%s.json' % (drive[0], stamp))
        result_path = os.path.join(
            self.data_dir, 'execution_result_%s_%s.json' % (drive[0], stamp))
        common = {
            'created': started, 'started_at': started, 'finished_at': finished,
            'status': status, 'requested': len(targets),
            'target_count': len(targets), 'target_bytes': 1234,
            'effective_bytes': 1234, 'fully_removed': 1, 'partial': 0,
            'dry_run': False,
        }
        common.update(extra)
        manifest = dict(common, targets=targets, outcomes=outcomes,
                        outcome_journal=manifest_path + '.outcomes.jsonl')
        result = dict(common, manifest=manifest_path, outcomes=outcomes)
        if backup is not None:
            manifest['backup'] = backup
            result['backup'] = backup
        self._write_json(os.path.basename(manifest_path), manifest)
        self._write_json(os.path.basename(result_path), result)
        return {'manifest': manifest_path, 'result': result_path,
                'journal': manifest_path + '.outcomes.jsonl'}

    def _counts(self):
        db = self.store._conn
        return {
            'runs': db.execute('SELECT COUNT(*) FROM runs').fetchone()[0],
            'items': db.execute('SELECT COUNT(*) FROM run_items').fetchone()[0],
            'artifacts': db.execute('SELECT COUNT(*) FROM artifacts').fetchone()[0],
            'sources': db.execute('SELECT COUNT(*) FROM source_files').fetchone()[0],
        }

    def _artifact(self, detail, artifact_type):
        return next(row for row in detail['artifacts']
                    if row['type'] == artifact_type)

    def _source_snapshot(self):
        snapshot = {}
        for root, dirs, files in os.walk(self.data_dir):
            dirs.sort()
            for name in sorted(files):
                if (name == 'history.db' or name.startswith('history.db-')
                        or name.startswith('history.db.')):
                    continue
                path = os.path.join(root, name)
                with open(path, 'rb') as stream:
                    content = stream.read()
                snapshot[os.path.relpath(path, self.data_dir)] = (
                    content, os.stat(path).st_mtime_ns)
        return snapshot

    # --------------------------------------------------------------- tests

    def test_schema_and_empty_api(self):
        self.store.ensure_schema()
        tables = {row[0] for row in self.store._conn.execute(
            "SELECT name FROM sqlite_master WHERE type='table'")}
        self.assertTrue({'runs', 'run_items', 'artifacts', 'source_files'}
                        .issubset(tables))
        self.assertEqual(self.store._conn.execute('PRAGMA user_version').fetchone()[0],
                         1)
        self.assertEqual(self.store.list_runs(), {
            'runs': [], 'total': 0, 'page': 1, 'page_size': 50, 'total_pages': 0})
        self.assertIsNone(self.store.get_run('missing'))
        self.store.close()
        self.store.close()  # close 幂等

    def test_duplicate_import_and_incremental_journal(self):
        paths = self._execution_pair('20260101_120000_000001_1')
        journal_row = {'path': 'C:\\cache\\20260101_120000_000001_1',
                       'action': 'direct',
                       'before': True, 'after': False, 'satisfied': True,
                       'removed': 2, 'remaining': 0}
        self._write_journal(os.path.basename(paths['journal']), [journal_row])
        backup = self._write_zip('backup_C_20260101_120000_000001_1.zip')
        # 把同一个 ZIP 关联到结果；重写来源是测试动作，不是导入器行为。
        for name in ('execution_manifest_C_20260101_120000_000001_1.json',
                     'execution_result_C_20260101_120000_000001_1.json'):
            path = os.path.join(self.data_dir, name)
            with open(path, encoding='utf-8') as stream:
                data = json.load(stream)
            data['backup'] = {'path': backup, 'complete': True}
            self._write_json(name, data)

        before = self._source_snapshot()
        first = self.store.import_all()
        self.assertEqual(first['scanned'], 4)
        self.assertEqual(first['parsed'], 4)
        self.assertEqual(self._counts(), {'runs': 1, 'items': 1,
                                          'artifacts': 4, 'sources': 4})
        listed = self.store.list_runs()
        self.assertEqual(listed['total'], 1)
        run_id = listed['runs'][0]['run_id']
        first_signature = listed['runs'][0]['source_signature']
        detail = self.store.get_run(run_id)
        self.assertEqual(detail['run']['backup_status'], 'COMPLETE')
        self.assertEqual(self._artifact(detail, 'BACKUP')['integrity'], 'VALID')
        self.assertEqual(self._source_snapshot(), before)

        second = self.store.import_all()
        self.assertEqual(second['skipped'], 4)
        self.assertEqual(second['parsed'], 0)
        self.assertEqual(self._counts(), {'runs': 1, 'items': 1,
                                          'artifacts': 4, 'sources': 4})
        self.assertEqual(self.store.list_runs()['runs'][0]['source_signature'],
                         first_signature)

        with open(paths['journal'], 'a', encoding='utf-8') as stream:
            stream.write(json.dumps({
                'path': 'C:\\cache\\journal-second', 'action': 'direct',
                'before': True, 'after': False, 'satisfied': True,
                'removed': 1, 'remaining': 0}) + '\n')
        before_append_import = self._source_snapshot()
        third = self.store.import_all()
        self.assertEqual(third['parsed'], 1)
        self.assertEqual(third['skipped'], 3)
        self.assertEqual(self._counts()['runs'], 1)
        self.assertEqual(self._counts()['items'], 2)
        self.assertNotEqual(self.store.list_runs()['runs'][0]['source_signature'],
                            first_signature)
        self.assertEqual(self._source_snapshot(), before_append_import)
        self.assertEqual(self.store.import_all()['skipped'], 4)

    def test_custom_journal_and_backup_names_attach_to_result(self):
        stamp = '20260101_130000_000016_1'
        paths = self._execution_pair(stamp)
        journal = self._write_journal('audit.outcomes.jsonl', [{
            'path': 'C:\\cache\\%s' % stamp, 'action': 'direct',
            'before': True, 'after': False, 'satisfied': True}])
        backup = self._write_zip('snapshot.zip')
        for path in (paths['manifest'], paths['result']):
            with open(path, encoding='utf-8') as stream:
                data = json.load(stream)
            data['outcome_journal'] = journal
            data['backup'] = {'path': backup, 'complete': True}
            self._write_json(os.path.basename(path), data)

        stats = self.store.import_all()
        self.assertEqual(stats['scanned'], 4)
        self.assertEqual(self._counts()['runs'], 1)
        self.assertEqual(self._counts()['items'], 1)
        detail = self.store.get_run(self.store.list_runs()['runs'][0]['run_id'])
        self.assertEqual(self._artifact(detail, 'JOURNAL')['path'], journal)
        self.assertEqual(self._artifact(detail, 'BACKUP')['path'], backup)
        self.assertEqual(detail['run']['backup_status'], 'COMPLETE')

    def test_filters_keyword_and_pagination(self):
        specs = [
            ('20260101_100000_000001_1', 'C', 'EXECUTED', 'needle-C', 'COMPLETE'),
            ('20260102_100000_000002_1', 'C', 'PARTIAL', 'cache-C2', 'FAILED'),
            ('20260103_100000_000003_1', 'D', 'ABORTED', 'needle-D', 'UNKNOWN'),
            ('20260104_100000_000004_1', 'D', 'EXECUTED', 'cache-D2', 'MISSING'),
            ('20260105_100000_000005_1', 'E', 'NOOP', 'cache-E', 'NOT_REQUESTED'),
        ]
        for stamp, drive, status, name, backup_status in specs:
            target = {'path': '%s\\%s' % (drive + ':\\', name), 'bytes': 10,
                      'tier': 'A', 'action': 'direct'}
            backup = None
            if backup_status == 'COMPLETE':
                path = self._write_zip('backup_%s_%s.zip' % (drive, stamp))
                backup = {'path': path, 'complete': True}
            elif backup_status == 'FAILED':
                path = self._write_zip('backup_%s_%s.zip' % (drive, stamp))
                backup = {'path': path, 'complete': False}
            elif backup_status == 'UNKNOWN':
                path = self._write_zip('backup_%s_%s.zip' % (drive, stamp))
                backup = {'path': path}  # 旧记录：完整性未知。
            elif backup_status == 'MISSING':
                backup = {'path': os.path.join(self.data_dir, 'backups',
                                               'missing_%s.zip' % stamp),
                          'complete': True}
            self._execution_pair(stamp, drive, status, targets=[target],
                                 outcomes=[], backup=backup,
                                 started='2026-01-%02d 10:00:00' % int(stamp[6:8]),
                                 finished='2026-01-%02d 10:01:00' % int(stamp[6:8]),
                                 backup_status=backup_status)
        self.store.import_all()

        page1 = self.store.list_runs(page=1, page_size=2)
        page2 = self.store.list_runs(page=2, page_size=2)
        page3 = self.store.list_runs(page=3, page_size=2)
        self.assertEqual((page1['total'], page1['total_pages']), (5, 3))
        self.assertEqual([len(page['runs']) for page in (page1, page2, page3)],
                         [2, 2, 1])
        ids = [row['run_id'] for page in (page1, page2, page3) for row in page['runs']]
        self.assertEqual(len(ids), len(set(ids)))
        self.assertEqual(page1['runs'][0]['started_at'], '2026-01-05T10:00:00')

        self.assertEqual(self.store.list_runs(drive='c')['total'], 2)
        self.assertEqual(self.store.list_runs(drive='D:\\')['total'], 2)
        self.assertEqual(self.store.list_runs(status='executed')['total'], 2)
        self.assertEqual(self.store.list_runs(backup_status='COMPLETE')['total'], 1)
        self.assertEqual(self.store.list_runs(backup_status='FAILED')['total'], 1)
        self.assertEqual(self.store.list_runs(backup_status='UNKNOWN')['total'], 1)
        self.assertEqual(self.store.list_runs(backup_status='MISSING')['total'], 1)
        self.assertEqual(self.store.list_runs(backup_status='NOT_REQUESTED')['total'], 1)
        self.assertEqual(self.store.list_runs(keyword='NEEDLE-c')['total'], 1)
        combined = self.store.list_runs(keyword='needle-d', drive='D',
                                        status='ABORTED',
                                        backup_status='UNKNOWN')
        self.assertEqual(combined['total'], 1)
        self.assertEqual(self.store.list_runs(keyword='%')['total'], 0)
        self.assertEqual(self.store.list_runs(page=99, page_size=2)['runs'], [])
        with self.assertRaises(ValueError):
            self.store.list_runs(page=0)
        with self.assertRaises(ValueError):
            self.store.list_runs(page_size=0)

    def test_legacy_fields_are_conservative(self):
        targets = [
            {'path': 'C:\\legacy\\direct', 'mb': 1.5, 'tier': 'A',
             'action': 'direct'},
            {'path': 'C:\\legacy\\thumb', 'mb': 2.0,
             'action': 'thumbcache_only'},
            {'path': 'C:\\legacy\\recycle', 'mb': 0.5,
             'action': 'empty_recycle_bin'},
            {'path': 'C:\\legacy\\explicit', 'bytes': 123, 'mb': 99.0,
             'action': 'direct'},
        ]
        outcomes = [
            {'path': targets[0]['path'], 'action': 'direct', 'after': False},
            {'path': targets[1]['path'], 'action': 'thumbcache_only',
             'after': False, 'remaining': 0},
            {'path': targets[2]['path'], 'action': 'empty_recycle_bin',
             'after': False, 'remaining': 0},
            {'path': targets[3]['path'], 'action': 'direct', 'after': True,
             'satisfied': False},
        ]
        backup = self._write_zip('backup_C_20260106_100000_000006_1.zip')
        paths = self._execution_pair(
            '20260106_100000_000006_1', status='PARTIAL', targets=targets,
            outcomes=outcomes, backup={'path': backup},
            target_bytes=None, effective_bytes=None,
            target_mb=4.0, effective_mb=3.5,
            free_before_mb=10.0, free_after_mb=12.0, observed_gain_mb=2.0)
        # _execution_pair 的 common 含显式 None；模拟旧文件时直接删除这些键。
        for path in (paths['manifest'], paths['result']):
            with open(path, encoding='utf-8') as stream:
                data = json.load(stream)
            for key in ('target_bytes', 'effective_bytes'):
                if data.get(key) is None:
                    data.pop(key, None)
            self._write_json(os.path.basename(path), data)

        self.store.import_all()
        detail = self.store.get_run(self.store.list_runs()['runs'][0]['run_id'])
        run = detail['run']
        self.assertEqual(run['target_bytes'], 4 * MB)
        self.assertEqual(run['effective_bytes'], int(3.5 * MB))
        self.assertTrue(run['estimated'])
        self.assertEqual(run['backup_status'], 'UNKNOWN')
        self.assertIsNone(run['backup_complete'])
        self.assertEqual(self._artifact(detail, 'BACKUP')['integrity'], 'VALID')
        by_path = {row['path']: row for row in detail['items']}
        direct = by_path[targets[0]['path']]
        self.assertEqual(direct['bytes'], int(1.5 * MB))
        self.assertTrue(direct['estimated'])
        self.assertIs(direct['satisfied'], True)
        self.assertIsNone(by_path[targets[1]['path']]['satisfied'])
        self.assertIsNone(by_path[targets[2]['path']]['satisfied'])
        explicit = by_path[targets[3]['path']]
        self.assertEqual(explicit['bytes'], 123)
        self.assertFalse(explicit['estimated'])
        self.assertIs(explicit['satisfied'], False)
        self.assertEqual(self._artifact(detail, 'JOURNAL')['integrity'], 'MISSING')

    def test_missing_journal_missing_zip_and_corrupt_zip(self):
        missing_zip = os.path.join(self.data_dir, 'backups', 'gone.zip')
        paths = self._execution_pair(
            '20260107_100000_000007_1', backup={'path': missing_zip,
                                               'complete': True})
        corrupt_zip = os.path.join(self.data_dir, 'backups', 'corrupt.zip')
        os.makedirs(os.path.dirname(corrupt_zip), exist_ok=True)
        with open(corrupt_zip, 'wb') as stream:
            stream.write(b'this is not a zip archive')
        self._execution_pair('20260108_100000_000008_1',
                             backup={'path': corrupt_zip, 'complete': True})
        unsafe_zip = self._write_zip(
            'unsafe.zip', {'../escape.txt': b'must never be extracted'})
        self._execution_pair('20260109_100000_000009_1',
                             backup={'path': unsafe_zip})
        self.store.import_all()

        runs = {row['result_path']: row for row in self.store.list_runs()['runs']}
        missing = self.store.get_run(runs[paths['result']]['run_id'])
        self.assertEqual(missing['run']['backup_status'], 'MISSING')
        self.assertEqual(self._artifact(missing, 'JOURNAL')['integrity'], 'MISSING')
        self.assertEqual(self._artifact(missing, 'BACKUP')['integrity'], 'MISSING')
        corrupt = self.store.get_run(runs[
            os.path.join(self.data_dir,
                         'execution_result_C_20260108_100000_000008_1.json')
        ]['run_id'])
        self.assertEqual(corrupt['run']['backup_status'], 'CORRUPT')
        self.assertEqual(self._artifact(corrupt, 'BACKUP')['integrity'], 'CORRUPT')
        unsafe = self.store.get_run(runs[
            os.path.join(self.data_dir,
                         'execution_result_C_20260109_100000_000009_1.json')
        ]['run_id'])
        self.assertEqual(unsafe['run']['backup_status'], 'CORRUPT')
        self.assertFalse(os.path.exists(os.path.join(self.data_dir, 'escape.txt')))

    def test_multi_drive_parent_and_children(self):
        child_c = self._execution_pair('20260110_100000_000010_1', drive='C',
                                       status='PARTIAL')
        child_d = self._execution_pair('20260110_100001_000011_1', drive='D',
                                       status='EXECUTED')
        backup = self._write_zip('backup_C_20260110_100000_000010_1.zip')
        # 将 ZIP 关联到 C 子运行。
        for path in (child_c['manifest'], child_c['result']):
            with open(path, encoding='utf-8') as stream:
                data = json.load(stream)
            data['backup'] = {'path': backup, 'complete': True}
            self._write_json(os.path.basename(path), data)
        parent = {
            'created': '2026-01-10 10:00:00', 'started_at': '2026-01-10 10:00:00',
            'finished_at': '2026-01-10 10:02:00', 'status': 'PARTIAL',
            'requested': 2, 'target_count': 2, 'fully_removed': 1, 'partial': 1,
            'target_mb': 2.0, 'effective_mb': 2.0,
            'per_drive': [
                {'drive': 'C:\\', 'letter': 'C', 'status': 'PARTIAL',
                 'target_count': 1, 'manifest': child_c['manifest'],
                 'backup': {'path': backup, 'complete': True}},
                {'drive': 'D:\\', 'letter': 'D', 'status': 'EXECUTED',
                 'target_count': 1, 'manifest': child_d['manifest']},
            ],
            'manifests': [child_c['manifest'], child_d['manifest']],
            'backups': [backup],
        }
        self._write_json('last_delete.json', parent)
        self._write_json('last_delete_C.json', {
            'created': '2026-01-10 10:00:00', 'status': 'PARTIAL',
            'target_count': 1, 'manifest': child_c['manifest'],
            'log_path': os.path.join(self.data_dir, 'execution_log_C.md')})

        self.store.import_all()
        listed = self.store.list_runs()
        self.assertEqual(listed['total'], 1)  # 列表不重复展示逐碟子运行。
        parent_id = listed['runs'][0]['run_id']
        self.assertEqual(listed['runs'][0]['kind'], 'MULTI')
        self.assertEqual(listed['runs'][0]['scope'], ['C:\\', 'D:\\'])
        detail = self.store.get_run(parent_id)
        self.assertEqual(detail['items'], [])
        self.assertEqual(len(detail['children']), 2)
        children = {row['drive']: row for row in detail['children']}
        self.assertEqual(set(children), {'C:\\', 'D:\\'})
        for child in children.values():
            self.assertEqual(child['parent_run_id'], parent_id)
        child_detail = self.store.get_run(children['C:\\']['run_id'])
        self.assertEqual(len(child_detail['items']), 1)
        self.assertEqual(child_detail['run']['backup_status'], 'COMPLETE')
        self.assertEqual(self.store.list_runs(drive='C')['total'], 1)
        self.assertEqual(self.store.list_runs(drive='D')['total'], 1)
        self.assertEqual(self.store.list_runs(
            keyword='cache\\20260110_100000_000010_1')['total'], 1)
        before = self._counts()
        self.store.import_all()
        self.assertEqual(self._counts(), before)

    def test_last_delete_only_and_unreferenced_backup_are_indexed(self):
        self._write_json('last_delete_C.json', {
            'created': '2026-01-11 10:00:00', 'status': 'EXECUTED',
            'target_count': 0, 'fully_removed': 0, 'partial': 0,
            'effective_mb': 0.0})
        self._write_zip('backup_Z_20260111_100000_000012_1.zip')
        self.store.import_all()
        runs = self.store.list_runs()['runs']
        self.assertEqual(len(runs), 2)
        by_drive = {row['drive']: row for row in runs}
        self.assertEqual(by_drive['C:\\']['status'], 'EXECUTED')
        self.assertEqual(by_drive['Z:\\']['status'], 'UNKNOWN')
        self.assertEqual(by_drive['Z:\\']['backup_status'], 'UNKNOWN')
        detail = self.store.get_run(by_drive['Z:\\']['run_id'])
        self.assertEqual(self._artifact(detail, 'BACKUP')['integrity'], 'VALID')

    def test_corrupt_database_raises_and_caller_can_rebuild(self):
        paths = self._execution_pair('20260112_100000_000013_1')
        self._write_journal(os.path.basename(paths['journal']), [{
            'path': 'C:\\cache\\20260112_100000_000013_1', 'action': 'direct',
            'before': True, 'after': False, 'satisfied': True}])
        self.store.import_all()
        expected = self.store.list_runs()
        expected_id = expected['runs'][0]['run_id']
        sources = self._source_snapshot()
        self.store.close()

        with open(self.store.db_path, 'wb') as stream:
            stream.write(b'corrupt sqlite database')
        broken = HistoryStore(self.data_dir)
        self.addCleanup(broken.close)
        with self.assertRaises(sqlite3.DatabaseError):
            broken.ensure_schema()
        broken.close()

        corrupt_path = self.store.db_path + '.corrupt.test'
        os.replace(self.store.db_path, corrupt_path)
        self.assertTrue(os.path.exists(corrupt_path))
        rebuilt = HistoryStore(self.data_dir)
        self.addCleanup(rebuilt.close)
        rebuilt.ensure_schema()
        rebuilt.import_all()
        actual = rebuilt.list_runs()
        self.assertEqual(actual['total'], expected['total'])
        self.assertEqual(actual['runs'][0]['run_id'], expected_id)
        self.assertEqual(len(rebuilt.get_run(expected_id)['items']), 1)
        self.assertEqual(rebuilt._conn.execute('PRAGMA integrity_check').fetchone()[0],
                         'ok')
        self.assertEqual(self._source_snapshot(), sources)

    def test_malformed_json_does_not_hide_valid_history(self):
        self._execution_pair('20260113_100000_000014_1')
        bad = os.path.join(self.data_dir,
                           'execution_result_C_20260113_110000_000015_1.json')
        with open(bad, 'w', encoding='utf-8') as stream:
            stream.write('{not json')
        stats = self.store.import_all()
        self.assertEqual(self.store.list_runs()['total'], 1)
        self.assertEqual(len(stats['errors']), 1)
        row = self.store._conn.execute(
            'SELECT error FROM source_files WHERE path=?', (bad,)).fetchone()
        self.assertIsNotNone(row['error'])


if __name__ == '__main__':
    unittest.main(verbosity=2)
