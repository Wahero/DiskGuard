#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""DiskGuard 清理历史的只读 SQLite 派生索引。

JSON、JSONL 与 ZIP 仍是审计真相；本模块只读取这些文件，并维护
``data_dir/history.db``。数据库损坏时直接抛出 sqlite3 异常，是否备份损坏
数据库并重建由调用方决定。
"""
from __future__ import annotations

import datetime as _datetime
import fnmatch
import hashlib
import json
import math
import ntpath
import os
import re
import sqlite3
import threading
import zipfile
from typing import Any, Dict, List, Optional, Tuple


MB = 1048576
SCHEMA_VERSION = 1
BACKUP_STATUSES = {
    'NOT_REQUESTED', 'COMPLETE', 'SKIPPED_SPACE', 'FAILED',
    'MISSING', 'CORRUPT', 'UNKNOWN',
}


def _now_iso() -> str:
    return _datetime.datetime.now(_datetime.timezone.utc).isoformat()


def _json_text(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True,
                      separators=(',', ':'))


def _path_key(path: str) -> str:
    return os.path.normcase(os.path.abspath(os.path.normpath(path)))


def _stable_id(prefix: str, value: str) -> str:
    digest = hashlib.sha256(value.encode('utf-8', 'surrogatepass')).hexdigest()
    return '%s_%s' % (prefix, digest[:24])


def _nullable_int(value: Any) -> Optional[int]:
    if value is None or isinstance(value, bool):
        return None
    try:
        number = float(value)
    except (TypeError, ValueError, OverflowError):
        return None
    if not math.isfinite(number):
        return None
    return int(number)


def _nullable_bool(value: Any) -> Optional[bool]:
    if value is None:
        return None
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)) and value in (0, 1):
        return bool(value)
    if isinstance(value, str):
        low = value.strip().lower()
        if low in ('1', 'true', 'yes', 'on'):
            return True
        if low in ('0', 'false', 'no', 'off'):
            return False
    return None


def _iso_timestamp(value: Any) -> Optional[str]:
    if value is None or value == '':
        return None
    try:
        if isinstance(value, (int, float)) and not isinstance(value, bool):
            dt = _datetime.datetime.fromtimestamp(value, _datetime.timezone.utc)
            return dt.isoformat()
        text = str(value).strip()
        if not text:
            return None
        if text.endswith('Z'):
            text = text[:-1] + '+00:00'
        dt = _datetime.datetime.fromisoformat(text)
        return dt.isoformat()
    except (TypeError, ValueError, OverflowError, OSError):
        return None


def _normalize_drive(value: Any) -> str:
    if not isinstance(value, str):
        return ''
    text = value.strip().upper().replace('/', '\\')
    match = re.match(r'^([A-Z])(?::|$)', text)
    return match.group(1) + ':\\' if match else ''


def _drive_from_path(path: Any) -> str:
    if not isinstance(path, str):
        return ''
    drive, _tail = ntpath.splitdrive(path)
    return _normalize_drive(drive)


def _bytes_value(data: Dict[str, Any], name: str) -> Tuple[Optional[int], bool]:
    """返回 (bytes, estimated)；显式 bytes 优先，mb 只作为旧记录回退。"""
    prefix = name[:-6] if name.endswith('_bytes') else name
    for key in (name, prefix + '_bytes'):
        if key in data and data[key] is not None:
            value = _nullable_int(data[key])
            if value is not None:
                return value, False
    for key in (prefix + '_mb', 'mb' if prefix == name else prefix + '_mb'):
        if key in data and data[key] is not None:
            try:
                value = float(data[key])
            except (TypeError, ValueError, OverflowError):
                continue
            if math.isfinite(value):
                return int(round(value * MB)), True
    return None, False


def _execution_identity(path: str) -> str:
    """result/manifest/journal/backup 同名 stamp 映射到同一个稳定身份。"""
    name = os.path.basename(path)
    low = name.lower()
    if low.endswith('.outcomes.jsonl'):
        name = name[:-len('.outcomes.jsonl')]
        low = name.lower()
    if low.endswith('.json'):
        name = name[:-5]
    elif low.endswith('.zip'):
        name = name[:-4]
    match = re.match(r'^execution_(?:result|manifest)_(.+)$', name,
                     flags=re.IGNORECASE)
    if not match:
        match = re.match(r'^backup_(.+)$', name, flags=re.IGNORECASE)
    if not match:
        return 'path:' + _path_key(path)
    suffix = match.group(1)
    drive_match = re.match(r'^([^_]+)_(.+)$', suffix)
    if drive_match:
        return 'execution:%s:%s' % (drive_match.group(1).upper(),
                                    drive_match.group(2))
    return 'execution:' + suffix.upper()


def _run_id_for_execution(path: str) -> str:
    return _stable_id('run', _execution_identity(path))


def _item_id(path: str) -> str:
    return _stable_id('item', _path_key(path))


def _artifact_id(path: str) -> str:
    return _stable_id('artifact', _path_key(path))


def _scope_from_data(data: Dict[str, Any], path_hint: str = '') -> List[str]:
    drives: List[str] = []

    def add(value: Any) -> None:
        if isinstance(value, (list, tuple)):
            for entry in value:
                add(entry)
            return
        drive = _normalize_drive(value)
        if drive and drive not in drives:
            drives.append(drive)

    add(data.get('drives'))
    add(data.get('scope'))
    scope_json = data.get('scope_json')
    if isinstance(scope_json, str):
        try:
            add(json.loads(scope_json))
        except (TypeError, ValueError):
            pass
    for row in data.get('per_drive') or []:
        if isinstance(row, dict):
            add(row.get('drive'))
            add(row.get('letter'))
    add(data.get('drive'))
    for key in ('targets', 'outcomes'):
        for row in data.get(key) or []:
            if isinstance(row, dict):
                add(_drive_from_path(row.get('path')))
    if not drives and path_hint:
        match = re.search(r'execution_(?:result|manifest)_([^_]+)_',
                          os.path.basename(path_hint), flags=re.IGNORECASE)
        if not match:
            match = re.search(r'backup_([^_]+)_', os.path.basename(path_hint),
                              flags=re.IGNORECASE)
        if not match:
            match = re.search(r'last_delete_([^_.]+)\.json$',
                              os.path.basename(path_hint), flags=re.IGNORECASE)
        if match:
            add(match.group(1))
    return drives


def _file_signature(path: str) -> Dict[str, Any]:
    """mtime_ns:size:sha256；读取期间变化的文件留待下一次导入。"""
    last_error: Optional[OSError] = None
    for _attempt in range(2):
        try:
            before = os.stat(path)
            digest = hashlib.sha256()
            with open(path, 'rb') as stream:
                while True:
                    chunk = stream.read(1024 * 1024)
                    if not chunk:
                        break
                    digest.update(chunk)
            after = os.stat(path)
            if (before.st_mtime_ns, before.st_size) != (after.st_mtime_ns,
                                                        after.st_size):
                last_error = OSError('source changed while it was being read')
                continue
            sha256 = digest.hexdigest()
            return {
                'mtime_ns': int(after.st_mtime_ns),
                'size_bytes': int(after.st_size),
                'sha256': sha256,
                'signature': '%d:%d:%s' % (after.st_mtime_ns, after.st_size,
                                           sha256),
            }
        except OSError as exc:
            last_error = exc
    if last_error is not None:
        raise last_error
    raise OSError('could not read source')


class HistoryStore:
    """DiskGuard 历史索引库。

    列表只返回顶层运行；多碟父运行的逐碟记录通过 ``parent_run_id`` 关联，
    并在 ``get_run(parent_id)['children']`` 中返回。未知运行返回 ``None``。
    """

    def __init__(self, data_dir: str):
        self.data_dir = os.path.abspath(os.fspath(data_dir))
        os.makedirs(self.data_dir, exist_ok=True)
        self.db_path = os.path.join(self.data_dir, 'history.db')
        self._lock = threading.RLock()
        self._conn = sqlite3.connect(self.db_path, timeout=30.0,
                                     check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        self._conn.execute('PRAGMA foreign_keys = ON')
        self._conn.execute('PRAGMA busy_timeout = 30000')
        self._artifact_errors: Dict[str, str] = {}

    def _db(self) -> sqlite3.Connection:
        if self._conn is None:
            raise sqlite3.ProgrammingError('HistoryStore is closed')
        return self._conn

    def ensure_schema(self) -> None:
        with self._lock:
            db = self._db()
            db.executescript(
                """
                CREATE TABLE IF NOT EXISTS runs (
                    run_id TEXT PRIMARY KEY,
                    parent_run_id TEXT REFERENCES runs(run_id) ON DELETE CASCADE,
                    kind TEXT NOT NULL DEFAULT 'SINGLE',
                    schema_version INTEGER NOT NULL DEFAULT 1,
                    started_at TEXT,
                    finished_at TEXT,
                    status TEXT NOT NULL DEFAULT 'UNKNOWN',
                    scope_json TEXT NOT NULL DEFAULT '[]',
                    requested_count INTEGER,
                    target_count INTEGER,
                    fully_removed INTEGER,
                    partial INTEGER,
                    target_bytes INTEGER,
                    effective_bytes INTEGER,
                    free_before_bytes INTEGER,
                    free_after_bytes INTEGER,
                    observed_gain_bytes INTEGER,
                    manifest_path TEXT,
                    result_path TEXT,
                    log_path TEXT,
                    backup_status TEXT NOT NULL DEFAULT 'UNKNOWN',
                    backup_path TEXT,
                    backup_complete INTEGER,
                    source_signature TEXT NOT NULL DEFAULT '',
                    imported_at TEXT NOT NULL,
                    estimated INTEGER NOT NULL DEFAULT 0,
                    metadata_json TEXT NOT NULL DEFAULT '{}'
                );
                CREATE TABLE IF NOT EXISTS run_items (
                    run_id TEXT NOT NULL REFERENCES runs(run_id) ON DELETE CASCADE,
                    item_id TEXT NOT NULL,
                    drive TEXT NOT NULL DEFAULT '',
                    path TEXT NOT NULL,
                    tier TEXT,
                    action TEXT NOT NULL DEFAULT 'direct',
                    bytes INTEGER,
                    before INTEGER,
                    after INTEGER,
                    satisfied INTEGER,
                    removed INTEGER,
                    remaining INTEGER,
                    errors_json TEXT,
                    backup_id TEXT,
                    estimated INTEGER NOT NULL DEFAULT 0,
                    PRIMARY KEY (run_id, item_id)
                );
                CREATE TABLE IF NOT EXISTS artifacts (
                    artifact_id TEXT PRIMARY KEY,
                    run_id TEXT NOT NULL REFERENCES runs(run_id) ON DELETE CASCADE,
                    type TEXT NOT NULL,
                    path TEXT NOT NULL UNIQUE,
                    "exists" INTEGER NOT NULL DEFAULT 0,
                    size_bytes INTEGER,
                    sha256 TEXT,
                    integrity TEXT NOT NULL DEFAULT 'UNKNOWN',
                    verified_at TEXT NOT NULL,
                    member_count INTEGER,
                    uncompressed_bytes INTEGER
                );
                CREATE TABLE IF NOT EXISTS source_files (
                    path TEXT PRIMARY KEY,
                    kind TEXT NOT NULL,
                    run_id TEXT REFERENCES runs(run_id) ON DELETE SET NULL,
                    signature TEXT,
                    mtime_ns INTEGER,
                    size_bytes INTEGER,
                    sha256 TEXT,
                    missing INTEGER NOT NULL DEFAULT 0,
                    imported_at TEXT NOT NULL,
                    error TEXT
                );
                CREATE INDEX IF NOT EXISTS idx_runs_parent
                    ON runs(parent_run_id);
                CREATE INDEX IF NOT EXISTS idx_runs_started
                    ON runs(started_at DESC);
                CREATE INDEX IF NOT EXISTS idx_runs_status
                    ON runs(status);
                CREATE INDEX IF NOT EXISTS idx_runs_backup_status
                    ON runs(backup_status);
                CREATE INDEX IF NOT EXISTS idx_items_run
                    ON run_items(run_id);
                CREATE INDEX IF NOT EXISTS idx_items_path
                    ON run_items(path);
                CREATE INDEX IF NOT EXISTS idx_items_drive
                    ON run_items(drive);
                CREATE INDEX IF NOT EXISTS idx_artifacts_run
                    ON artifacts(run_id);
                CREATE INDEX IF NOT EXISTS idx_artifacts_path
                    ON artifacts(path);
                CREATE INDEX IF NOT EXISTS idx_sources_run
                    ON source_files(run_id);
                PRAGMA user_version = 1;
                """
            )

    def close(self) -> None:
        with self._lock:
            if self._conn is not None:
                self._conn.close()
                self._conn = None

    # ---------------------------------------------------------- 扫描与导入

    def _signature_for(self, path: str) -> Dict[str, Any]:
        """stat 未变化时复用旧签名；只有新增或修改才读取内容计算 SHA-256。"""
        try:
            st = os.stat(path)
        except OSError as exc:
            raise exc
        old = self._db().execute(
            'SELECT signature, mtime_ns, size_bytes, sha256, missing '
            'FROM source_files WHERE path=?', (path,)).fetchone()
        if (old is not None and not old['missing'] and old['signature']
                and int(old['mtime_ns'] or -1) == int(st.st_mtime_ns)
                and int(old['size_bytes'] or -1) == int(st.st_size)):
            return {
                'mtime_ns': int(st.st_mtime_ns), 'size_bytes': int(st.st_size),
                'sha256': old['sha256'], 'signature': old['signature'],
            }
        return _file_signature(path)

    def _discover_files(self) -> List[Dict[str, Any]]:
        found: Dict[str, Dict[str, Any]] = {}

        def kind_for(name: str) -> Optional[str]:
            low = name.lower()
            if fnmatch.fnmatchcase(low, 'execution_result_*.json'):
                return 'RESULT'
            if fnmatch.fnmatchcase(low, 'execution_manifest_*.json'):
                return 'MANIFEST'
            if fnmatch.fnmatchcase(low, '*.outcomes.jsonl'):
                return 'JOURNAL'
            if fnmatch.fnmatchcase(low, 'last_delete*.json'):
                return 'LAST_DELETE'
            return None

        try:
            entries = list(os.scandir(self.data_dir))
        except OSError:
            entries = []
        for entry in entries:
            kind = kind_for(entry.name)
            if not kind:
                continue
            try:
                if not entry.is_file():
                    continue
            except OSError:
                continue
            path = os.path.abspath(entry.path)
            found[_path_key(path)] = {'path': path, 'kind': kind}

        backup_dir = os.path.join(self.data_dir, 'backups')
        try:
            for entry in os.scandir(backup_dir):
                if not entry.name.lower().endswith('.zip'):
                    continue
                try:
                    if not entry.is_file():
                        continue
                except OSError:
                    continue
                path = os.path.abspath(entry.path)
                found[_path_key(path)] = {'path': path, 'kind': 'BACKUP'}
        except OSError:
            pass

        records = list(found.values())
        for record in records:
            try:
                record.update(self._signature_for(record['path']))
            except OSError as exc:
                record.update({'signature': None, 'mtime_ns': None,
                               'size_bytes': None, 'sha256': None,
                               'error': str(exc)})
        order = {'MANIFEST': 0, 'JOURNAL': 1, 'RESULT': 2,
                 'LAST_DELETE': 3, 'BACKUP': 4}
        records.sort(key=lambda row: (order[row['kind']],
                                      row['path'].lower(), row['path']))
        return records

    def _load_aliases(self) -> Tuple[Dict[str, str], Dict[str, str]]:
        aliases: Dict[str, str] = {}
        identities: Dict[str, str] = {}
        db = self._db()
        rows = db.execute(
            "SELECT path, run_id FROM artifacts "
            "WHERE type IN ('MANIFEST', 'RESULT', 'JOURNAL')"
        ).fetchall()
        for row in rows:
            path = row['path']
            aliases[_path_key(path)] = row['run_id']
            identities[_execution_identity(path)] = row['run_id']
        rows = db.execute(
            "SELECT path, run_id FROM source_files "
            "WHERE kind IN ('MANIFEST', 'RESULT', 'JOURNAL', 'BACKUP') "
            "AND run_id IS NOT NULL"
        ).fetchall()
        for row in rows:
            path = row['path']
            aliases[_path_key(path)] = row['run_id']
            identities[_execution_identity(path)] = row['run_id']
        return aliases, identities

    def _resolve_reference(self, value: Any) -> Optional[str]:
        if not isinstance(value, str) or not value.strip():
            return None
        path = value.strip()
        if not os.path.isabs(path):
            path = os.path.join(self.data_dir, path)
        return os.path.abspath(os.path.normpath(path))

    def _resolve_run(self, value: Any, aliases: Dict[str, str],
                     identities: Dict[str, str]) -> Optional[str]:
        path = self._resolve_reference(value)
        if not path:
            return None
        key = _path_key(path)
        if key in aliases:
            return aliases[key]
        identity = _execution_identity(path)
        if identity in identities:
            return identities[identity]
        if identity.startswith('execution:'):
            run_id = _stable_id('run', identity)
            identities[identity] = run_id
            return run_id
        return None

    def _upsert_run(self, values: Dict[str, Any]) -> None:
        # backup_complete 的显式 NULL 表示“未知”，必须能覆盖旧值。
        values = {key: value for key, value in values.items()
                  if value is not None or key == 'backup_complete'}
        if 'run_id' not in values:
            raise ValueError('run_id is required')
        values.setdefault('imported_at', _now_iso())
        columns = list(values)
        placeholders = ','.join('?' for _ in columns)
        updates = []
        for column in columns:
            if column == 'run_id':
                continue
            if column == 'estimated':
                updates.append('estimated=MAX(runs.estimated, excluded.estimated)')
            elif column == 'schema_version':
                updates.append('schema_version=MAX(runs.schema_version, '
                               'excluded.schema_version)')
            elif column == 'kind':
                updates.append("kind=CASE WHEN runs.kind='MULTI' THEN "
                               "runs.kind ELSE excluded.kind END")
            elif column == 'backup_complete':
                updates.append('backup_complete=excluded.backup_complete')
            else:
                updates.append('%s=COALESCE(excluded.%s, runs.%s)' %
                               (column, column, column))
        sql = 'INSERT INTO runs (%s) VALUES (%s) ON CONFLICT(run_id) DO UPDATE SET %s' % (
            ','.join(columns), placeholders, ','.join(updates))
        self._db().execute(sql, [values[column] for column in columns])

    def _ensure_run(self, run_id: str, path: str) -> None:
        row = self._db().execute('SELECT 1 FROM runs WHERE run_id=?',
                                 (run_id,)).fetchone()
        if row is not None:
            return
        scope = _scope_from_data({}, path)
        self._upsert_run({
            'run_id': run_id,
            'kind': 'SINGLE',
            'schema_version': SCHEMA_VERSION,
            'status': 'UNKNOWN',
            'scope_json': _json_text(scope),
            'backup_status': 'UNKNOWN',
            'source_signature': '',
            'imported_at': _now_iso(),
            'estimated': 0,
            'metadata_json': '{}',
        })

    def _backup_info(self, data: Dict[str, Any]) -> Dict[str, Any]:
        infos: List[Dict[str, Any]] = []

        def inspect(value: Any) -> None:
            if isinstance(value, dict):
                path = self._resolve_reference(value.get('path'))
                complete = _nullable_bool(value.get('complete'))
                explicit = value.get('backup_status') or value.get('status')
                explicit = str(explicit).upper() if explicit is not None else ''
                infos.append({'path': path, 'complete': complete,
                              'status': explicit, 'value': value})
            elif isinstance(value, str) and value.strip():
                infos.append({'path': self._resolve_reference(value),
                              'complete': None, 'status': '', 'value': value})

        inspect(data.get('backup'))
        backups = data.get('backups')
        if isinstance(backups, list):
            for value in backups:
                inspect(value)
        elif isinstance(backups, (str, dict)):
            inspect(backups)
        for row in data.get('per_drive') or []:
            if isinstance(row, dict):
                inspect(row.get('backup'))
                if isinstance(row.get('backups'), list):
                    for value in row['backups']:
                        inspect(value)

        # 父记录的 backups 路径列表常与 per_drive.backup 重复；合并时保留
        # 带有明确 complete 的那份信息，避免把已知完整性降级成 UNKNOWN。
        merged: List[Dict[str, Any]] = []
        for info in infos:
            same = None
            if info['path']:
                same = next((row for row in merged
                             if row['path'] == info['path']), None)
            if same is None:
                merged.append(info)
            elif same['complete'] is None and info['complete'] is not None:
                merged[merged.index(same)] = info
        infos = merged

        present = bool(infos) or 'backup_status' in data or 'backup' in data
        if data.get('backup_enabled') is False and not infos:
            present = True
        if not present:
            return {'present': False}

        paths = [info['path'] for info in infos if info['path']]
        path = paths[0] if paths else None
        explicit_status = str(data.get('backup_status') or '').upper()
        if explicit_status not in BACKUP_STATUSES:
            explicit_status = ''

        if len(infos) == 1:
            info = infos[0]
            complete = info['complete']
            status = info['status'] if info['status'] in BACKUP_STATUSES else ''
            value = info['value']
            if complete is None and isinstance(value, dict) and value.get('error'):
                status = 'FAILED'
            elif complete is False:
                if isinstance(value, dict) and value.get('policy_skip'):
                    status = 'SKIPPED_SPACE'
                else:
                    status = 'FAILED'
            elif complete is True:
                status = 'COMPLETE'
            if path and complete is None:
                status = 'UNKNOWN'
            if not status:
                status = explicit_status or ('UNKNOWN' if path else 'NOT_REQUESTED')
        elif infos:
            completes = [info['complete'] for info in infos]
            if any(value is False for value in completes):
                complete = False
            elif completes and all(value is True for value in completes):
                complete = True
            else:
                complete = None
            statuses = [info['status'] for info in infos
                        if info['status'] in BACKUP_STATUSES]
            if 'FAILED' in statuses:
                status = 'FAILED'
            elif 'SKIPPED_SPACE' in statuses:
                status = 'SKIPPED_SPACE'
            elif 'UNKNOWN' in statuses or complete is None:
                status = 'UNKNOWN'
            elif complete is True:
                status = 'COMPLETE'
            else:
                status = explicit_status or 'UNKNOWN'
            if path and complete is None:
                status = 'UNKNOWN'
        else:
            complete = None
            status = explicit_status or 'UNKNOWN'

        return {'present': True, 'path': path, 'complete': complete,
                'status': status}

    def _summary(self, data: Dict[str, Any], path: str, run_id: str,
                 kind: str = 'SINGLE') -> Dict[str, Any]:
        status = str(data.get('status') or '').strip().upper()
        scope = _scope_from_data(data, path)
        started = _iso_timestamp(data.get('started_at') or data.get('created')
                                 or data.get('ts'))
        finished = _iso_timestamp(data.get('finished_at'))
        schema_version = _nullable_int(data.get('schema_version',
                                                data.get('version')))
        values: Dict[str, Any] = {
            'run_id': run_id,
            'kind': kind,
            'schema_version': schema_version or SCHEMA_VERSION,
            'imported_at': _now_iso(),
        }
        if status:
            values['status'] = status
        if started:
            values['started_at'] = started
        if finished:
            values['finished_at'] = finished
        if scope:
            values['scope_json'] = _json_text(scope)

        for key in ('requested_count', 'target_count', 'fully_removed', 'partial'):
            if key in data:
                value = _nullable_int(data.get(key))
                if value is not None:
                    values[key] = value
        targets = data.get('targets')
        if 'target_count' not in values and isinstance(targets, list):
            values['target_count'] = len(targets)

        estimated = False
        for key in ('target_bytes', 'effective_bytes', 'free_before_bytes',
                    'free_after_bytes', 'observed_gain_bytes'):
            value, was_estimated = _bytes_value(data, key)
            if value is not None:
                values[key] = value
                estimated = estimated or was_estimated
        if estimated:
            values['estimated'] = 1

        for key, source_keys in (
                ('manifest_path', ('manifest', 'manifest_path')),
                ('result_path', ('result_path',)),
                ('log_path', ('log_path',))):
            for source_key in source_keys:
                resolved = self._resolve_reference(data.get(source_key))
                if resolved:
                    values[key] = resolved
                    break

        backup = self._backup_info(data)
        if backup['present']:
            values['backup_status'] = backup['status']
            if backup.get('path'):
                values['backup_path'] = backup['path']
            values['backup_complete'] = backup.get('complete')
        return values

    def _add_artifact(self, run_id: str, artifact_type: str,
                      value: Any) -> Optional[str]:
        path = self._resolve_reference(value)
        if not path:
            return None
        artifact_id = _artifact_id(path)
        db = self._db()
        existing = db.execute('SELECT run_id, type FROM artifacts '
                              'WHERE artifact_id=?', (artifact_id,)).fetchone()
        if existing is not None and existing['run_id'] != run_id:
            # 同一路径只属于一个运行；父记录不抢走逐碟子记录的附件。
            return artifact_id
        db.execute(
            """
            INSERT INTO artifacts
                (artifact_id, run_id, type, path, "exists", integrity, verified_at)
            VALUES (?, ?, ?, ?, 0, 'UNKNOWN', ?)
            ON CONFLICT(artifact_id) DO UPDATE SET
                type=CASE WHEN artifacts.type='UNKNOWN' THEN excluded.type
                          ELSE artifacts.type END,
                verified_at=excluded.verified_at
            """,
            (artifact_id, run_id, artifact_type, path, _now_iso()),
        )
        return artifact_id

    def _upsert_item(self, run_id: str, item: Dict[str, Any]) -> None:
        path = item.get('path')
        if not isinstance(path, str) or not path:
            return
        item_id = _item_id(path)
        values = {
            'run_id': run_id,
            'item_id': item_id,
            'drive': item.get('drive') or _drive_from_path(path),
            'path': path,
            'tier': item.get('tier'),
            'action': item.get('action') or 'direct',
            'bytes': item.get('bytes'),
            'before': item.get('before'),
            'after': item.get('after'),
            'satisfied': item.get('satisfied'),
            'removed': item.get('removed'),
            'remaining': item.get('remaining'),
            'errors_json': item.get('errors_json'),
            'backup_id': item.get('backup_id'),
            'estimated': 1 if item.get('estimated') else 0,
        }
        columns = list(values)
        updates = []
        for column in columns:
            if column in ('run_id', 'item_id'):
                continue
            if column == 'path':
                updates.append('path=excluded.path')
            elif column == 'estimated':
                updates.append('estimated=MAX(run_items.estimated, '
                               'excluded.estimated)')
            elif column == 'satisfied':
                updates.append('satisfied=CASE WHEN excluded.satisfied IS NULL '
                               'THEN run_items.satisfied ELSE excluded.satisfied END')
            else:
                updates.append('%s=COALESCE(excluded.%s, run_items.%s)' %
                               (column, column, column))
        sql = 'INSERT INTO run_items (%s) VALUES (%s) ' \
              'ON CONFLICT(run_id, item_id) DO UPDATE SET %s' % (
                  ','.join(columns), ','.join('?' for _ in columns),
                  ','.join(updates))
        self._db().execute(sql, [values[column] for column in columns])

    def _target_item(self, row: Dict[str, Any], run_id: str) -> Dict[str, Any]:
        value, estimated = _bytes_value(row, 'bytes')
        return {
            'run_id': run_id,
            'path': row.get('path'),
            'drive': _drive_from_path(row.get('path')),
            'tier': row.get('tier'),
            'action': str(row.get('action') or 'direct').strip().lower(),
            'bytes': value,
            'estimated': estimated,
        }

    def _outcome_item(self, row: Dict[str, Any], run_id: str) -> Dict[str, Any]:
        action = str(row.get('action') or 'direct').strip().lower()
        after = _nullable_bool(row.get('after'))
        satisfied = _nullable_bool(row.get('satisfied'))
        if 'satisfied' not in row and action == 'direct' and after is not None:
            satisfied = not after
        value, estimated = _bytes_value(row, 'bytes')
        errors = row.get('errors')
        return {
            'run_id': run_id,
            'path': row.get('path'),
            'drive': _drive_from_path(row.get('path')),
            'tier': row.get('tier'),
            'action': action,
            'bytes': value,
            'estimated': estimated,
            'before': _nullable_bool(row.get('before')),
            'after': after,
            'satisfied': satisfied,
            'removed': _nullable_int(row.get('removed')),
            'remaining': _nullable_int(row.get('remaining')),
            'errors_json': _json_text(errors) if errors is not None else None,
        }

    def _apply_items(self, run_id: str, data: Dict[str, Any]) -> None:
        targets = data.get('targets')
        if isinstance(targets, list):
            for row in targets:
                if isinstance(row, dict):
                    self._upsert_item(run_id, self._target_item(row, run_id))
        outcomes = data.get('outcomes')
        if isinstance(outcomes, list):
            for row in outcomes:
                if isinstance(row, dict):
                    self._upsert_item(run_id, self._outcome_item(row, run_id))

    def _execution_artifacts(self, run_id: str, data: Dict[str, Any],
                             source_path: str, source_type: str) -> None:
        self._add_artifact(run_id, source_type, source_path)
        manifest = self._resolve_reference(data.get('manifest'))
        if source_type == 'MANIFEST':
            manifest = manifest or source_path
        result = source_path if source_type == 'RESULT' else \
            self._resolve_reference(data.get('result_path'))
        if manifest:
            self._add_artifact(run_id, 'MANIFEST', manifest)
            journal = self._resolve_reference(data.get('outcome_journal'))
            self._add_artifact(run_id, 'JOURNAL',
                               journal or manifest + '.outcomes.jsonl')
        if result:
            self._add_artifact(run_id, 'RESULT', result)
        log_path = self._resolve_reference(data.get('log_path'))
        if log_path:
            self._add_artifact(run_id, 'LOG', log_path)

        backup = data.get('backup')
        if isinstance(backup, dict):
            self._add_artifact(run_id, 'BACKUP', backup.get('path'))
        elif isinstance(backup, str):
            self._add_artifact(run_id, 'BACKUP', backup)
        backups = data.get('backups')
        if isinstance(backups, list):
            for value in backups:
                if isinstance(value, dict):
                    self._add_artifact(run_id, 'BACKUP', value.get('path'))
                else:
                    self._add_artifact(run_id, 'BACKUP', value)

    def _apply_execution(self, data: Dict[str, Any], path: str,
                         source_type: str, run_id: str) -> None:
        self._ensure_run(run_id, path)
        values = self._summary(data, path, run_id, 'SINGLE')
        if source_type == 'MANIFEST':
            values['manifest_path'] = path
        else:
            values['result_path'] = path
        self._upsert_run(values)
        self._execution_artifacts(run_id, data, path, source_type)
        self._apply_items(run_id, data)

    def _read_journal(self, path: str) -> Tuple[List[Dict[str, Any]], List[str]]:
        records: List[Dict[str, Any]] = []
        errors: List[str] = []
        with open(path, 'r', encoding='utf-8-sig') as stream:
            for line_number, line in enumerate(stream, 1):
                if not line.strip():
                    continue
                try:
                    row = json.loads(line)
                    if not isinstance(row, dict):
                        raise ValueError('journal row is not an object')
                    records.append(row)
                except (TypeError, ValueError) as exc:
                    errors.append('line %d: %s' % (line_number, exc))
        return records, errors

    def _apply_journal(self, records: List[Dict[str, Any]], path: str,
                       run_id: str) -> None:
        self._ensure_run(run_id, path)
        artifact_id = self._add_artifact(run_id, 'JOURNAL', path)
        if artifact_id:
            self._artifact_errors.setdefault(artifact_id, '')
        for row in records:
            self._upsert_item(run_id, self._outcome_item(row, run_id))

    def _child_run_for(self, row: Dict[str, Any], parent_id: str,
                       aliases: Dict[str, str], identities: Dict[str, str],
                       parent_data: Dict[str, Any]) -> str:
        for key in ('manifest', 'result', 'result_path'):
            run_id = self._resolve_run(row.get(key), aliases, identities)
            if run_id:
                break
        else:
            drive = _normalize_drive(row.get('drive') or row.get('letter'))
            run_id = _stable_id('run', 'child:%s:%s' % (parent_id, drive))
        self._ensure_run(run_id, str(row.get('manifest') or
                                     row.get('result_path') or parent_id))
        values = self._summary(row, str(row.get('manifest') or
                                        row.get('result_path') or parent_id),
                               run_id, 'SINGLE')
        values['parent_run_id'] = parent_id
        if not values.get('started_at'):
            started = _iso_timestamp(parent_data.get('started_at') or
                                     parent_data.get('created'))
            if started:
                values['started_at'] = started
        if not values.get('finished_at'):
            finished = _iso_timestamp(parent_data.get('finished_at'))
            if finished:
                values['finished_at'] = finished
        if row.get('manifest'):
            values['manifest_path'] = self._resolve_reference(row.get('manifest'))
        if row.get('result_path'):
            values['result_path'] = self._resolve_reference(row.get('result_path'))
        self._upsert_run(values)
        self._add_artifact(run_id, 'MANIFEST', row.get('manifest'))
        self._add_artifact(run_id, 'RESULT', row.get('result_path'))
        if row.get('manifest'):
            self._add_artifact(run_id, 'JOURNAL',
                               row.get('manifest') + '.outcomes.jsonl')
        self._add_artifact(run_id, 'LOG', row.get('log_path'))
        backup = row.get('backup')
        if isinstance(backup, dict):
            self._add_artifact(run_id, 'BACKUP', backup.get('path'))
        elif isinstance(backup, str):
            self._add_artifact(run_id, 'BACKUP', backup)
        return run_id

    def _apply_last_delete(self, data: Dict[str, Any], path: str,
                           aliases: Dict[str, str],
                           identities: Dict[str, str]) -> str:
        per_drive = data.get('per_drive')
        if isinstance(per_drive, list) and per_drive:
            parent_id = _stable_id('run', 'last-delete:' + _path_key(path))
            self._ensure_run(parent_id, path)
            values = self._summary(data, path, parent_id, 'MULTI')
            values['metadata_json'] = _json_text({'per_drive': per_drive})
            self._upsert_run(values)
            self._add_artifact(parent_id, 'RESULT', path)
            self._add_artifact(parent_id, 'LOG', data.get('log_path'))
            for row in per_drive:
                if isinstance(row, dict):
                    self._child_run_for(row, parent_id, aliases, identities, data)
            # 父记录只保留自己独有的附件；共享 ZIP 归逐碟子记录。
            backups = data.get('backups')
            if isinstance(backups, list):
                for value in backups:
                    if isinstance(value, dict):
                        self._add_artifact(parent_id, 'BACKUP', value.get('path'))
                    else:
                        self._add_artifact(parent_id, 'BACKUP', value)
            return parent_id

        reference = data.get('manifest') or data.get('result_path')
        run_id = self._resolve_run(reference, aliases, identities)
        if run_id:
            self._ensure_run(run_id, path)
            values = self._summary(data, path, run_id, 'SINGLE')
            self._upsert_run(values)
        else:
            run_id = _stable_id('run', 'last-delete:' + _path_key(path))
            self._ensure_run(run_id, path)
            kind = 'MULTI' if len(_scope_from_data(data, path)) > 1 else 'SINGLE'
            self._upsert_run(self._summary(data, path, run_id, kind))
        self._add_artifact(run_id, 'RESULT', path)
        self._add_artifact(run_id, 'LOG', data.get('log_path'))
        backup = data.get('backup')
        if isinstance(backup, dict):
            self._add_artifact(run_id, 'BACKUP', backup.get('path'))
        elif isinstance(backup, str):
            self._add_artifact(run_id, 'BACKUP', backup)
        return run_id

    def _artifact_owner(self, path: str) -> Optional[str]:
        row = self._db().execute('SELECT run_id FROM artifacts WHERE path=?',
                                 (path,)).fetchone()
        return row['run_id'] if row is not None else None

    def _apply_backup(self, path: str, aliases: Dict[str, str],
                      identities: Dict[str, str]) -> str:
        identity = _execution_identity(path)
        run_id = self._artifact_owner(path) or identities.get(identity) or \
            aliases.get(_path_key(path))
        if not run_id:
            run_id = _stable_id('run', identity)
            identities[identity] = run_id
        aliases[_path_key(path)] = run_id
        self._ensure_run(run_id, path)
        # ZIP 是附件，不是运行摘要；不能用默认 UNKNOWN 状态覆盖 result。
        existing = self._db().execute(
            'SELECT backup_path FROM runs WHERE run_id=?', (run_id,)).fetchone()
        values = {'run_id': run_id, 'imported_at': _now_iso()}
        if not existing['backup_path']:
            values.update({'backup_status': 'UNKNOWN', 'backup_path': path,
                           'backup_complete': None})
        self._upsert_run(values)
        self._add_artifact(run_id, 'BACKUP', path)
        return run_id

    def _known_run_id(self, run_id: Optional[str]) -> Optional[str]:
        if not run_id:
            return None
        row = self._db().execute('SELECT 1 FROM runs WHERE run_id=?',
                                 (run_id,)).fetchone()
        return run_id if row is not None else None

    def _record_source(self, record: Dict[str, Any], run_id: Optional[str],
                       error: Optional[str] = None) -> None:
        self._db().execute(
            """
            INSERT INTO source_files
                (path, kind, run_id, signature, mtime_ns, size_bytes, sha256,
                 missing, imported_at, error)
            VALUES (?, ?, ?, ?, ?, ?, ?, 0, ?, ?)
            ON CONFLICT(path) DO UPDATE SET
                kind=excluded.kind,
                run_id=excluded.run_id,
                signature=excluded.signature,
                mtime_ns=excluded.mtime_ns,
                size_bytes=excluded.size_bytes,
                sha256=excluded.sha256,
                missing=0,
                imported_at=excluded.imported_at,
                error=excluded.error
            """,
            (record['path'], record['kind'], run_id, record.get('signature'),
             record.get('mtime_ns'), record.get('size_bytes'),
             record.get('sha256'), _now_iso(), error),
        )

    def _source_error_artifact(self, record: Dict[str, Any], run_id: Optional[str],
                               error: str) -> None:
        if not run_id:
            return
        artifact_type = {'RESULT': 'RESULT', 'MANIFEST': 'MANIFEST',
                         'JOURNAL': 'JOURNAL',
                         'LAST_DELETE': 'RESULT'}.get(record['kind'])
        if artifact_type:
            artifact_id = self._add_artifact(run_id, artifact_type, record['path'])
            if artifact_id:
                self._artifact_errors[artifact_id] = error

    def import_all(self) -> Dict[str, Any]:
        """增量导入所有受支持来源；返回扫描/解析/跳过计数与错误列表。"""
        with self._lock:
            self.ensure_schema()
            records = self._discover_files()
            aliases, identities = self._load_aliases()
            for record in records:
                if record['kind'] in ('MANIFEST', 'RESULT', 'JOURNAL', 'BACKUP'):
                    run_id = _run_id_for_execution(record['path'])
                    aliases[_path_key(record['path'])] = run_id
                    identities[_execution_identity(record['path'])] = run_id

            stats: Dict[str, Any] = {
                'scanned': len(records), 'parsed': 0, 'imported': 0,
                'updated': 0, 'skipped': 0, 'errors': [],
            }
            self._artifact_errors = {}
            db = self._db()
            with db:
                for record in records:
                    path = record['path']
                    kind = record['kind']
                    old = db.execute('SELECT signature, missing, run_id '
                                     'FROM source_files WHERE path=?',
                                     (path,)).fetchone()
                    if record.get('error'):
                        error = record['error']
                        run_id = self._known_run_id(
                            aliases.get(_path_key(path)) or
                            (old['run_id'] if old else None))
                        self._record_source(record, run_id, error)
                        stats['errors'].append('%s: %s' % (path, error))
                        continue
                    if old is not None and old['signature'] == record['signature'] \
                            and not old['missing']:
                        stats['skipped'] += 1
                        continue
                    stats['parsed'] += 1
                    stats['updated' if old is not None else 'imported'] += 1
                    try:
                        if kind in ('MANIFEST', 'RESULT', 'LAST_DELETE'):
                            with open(path, 'r', encoding='utf-8-sig') as stream:
                                data = json.load(stream)
                            if not isinstance(data, dict):
                                raise ValueError('source JSON is not an object')
                            if kind == 'LAST_DELETE':
                                run_id = self._apply_last_delete(data, path,
                                                                 aliases,
                                                                 identities)
                            else:
                                run_id = _run_id_for_execution(path)
                                self._apply_execution(data, path, kind, run_id)
                                aliases[_path_key(path)] = run_id
                                identities[_execution_identity(path)] = run_id
                            error = None
                        elif kind == 'JOURNAL':
                            rows, journal_errors = self._read_journal(path)
                            run_id = self._artifact_owner(path) or \
                                _run_id_for_execution(path)
                            self._apply_journal(rows, path, run_id)
                            aliases[_path_key(path)] = run_id
                            identities[_execution_identity(path)] = run_id
                            error = '; '.join(journal_errors) or None
                            if error:
                                stats['errors'].append('%s: %s' % (path, error))
                        elif kind == 'BACKUP':
                            run_id = self._apply_backup(path, aliases, identities)
                            error = None
                        else:
                            run_id, error = None, 'unsupported source kind'
                    except (OSError, TypeError, ValueError) as exc:
                        run_id = self._known_run_id(
                            aliases.get(_path_key(path)) or
                            (old['run_id'] if old else None))
                        error = str(exc)
                        stats['errors'].append('%s: %s' % (path, error))
                    self._record_source(record, run_id, error)
                    if error and kind != 'JOURNAL':
                        self._source_error_artifact(record, run_id, error)

                discovered = {_path_key(record['path']) for record in records}
                for row in db.execute('SELECT path FROM source_files').fetchall():
                    if _path_key(row['path']) not in discovered:
                        db.execute('UPDATE source_files SET missing=1 WHERE path=?',
                                   (row['path'],))
                self._refresh_artifacts()
                self._refresh_run_aggregates()
                self._refresh_backup_statuses()
                self._refresh_source_signatures()
            stats['runs'] = db.execute('SELECT COUNT(*) FROM runs').fetchone()[0]
            return stats

    # ------------------------------------------------------------ 文件校验

    def _inspect_zip(self, path: str) -> Dict[str, Any]:
        result: Dict[str, Any] = {'exists': 0, 'size_bytes': None,
                                  'integrity': 'MISSING', 'member_count': None,
                                  'uncompressed_bytes': None}
        try:
            stat = os.stat(path)
        except OSError:
            return result
        result['exists'] = 1
        result['size_bytes'] = int(stat.st_size)
        if not os.path.isfile(path):
            result['integrity'] = 'CORRUPT'
            return result
        try:
            with zipfile.ZipFile(path, 'r') as archive:
                infos = archive.infolist()
                seen = set()
                total = 0
                for info in infos:
                    name = info.filename.replace('\\', '/')
                    parts = name.split('/')
                    if (not name or name.startswith('/') or '..' in parts
                            or re.match(r'^[A-Za-z]:', name)):
                        raise ValueError('unsafe ZIP member path: %s' % name)
                    if name in seen:
                        raise ValueError('duplicate ZIP member: %s' % name)
                    if info.flag_bits & 0x1:
                        raise ValueError('encrypted ZIP member: %s' % name)
                    seen.add(name)
                    total += int(info.file_size)
                bad = archive.testzip()
                if bad is not None:
                    raise zipfile.BadZipFile('CRC failure: %s' % bad)
                result.update({'integrity': 'VALID', 'member_count': len(infos),
                               'uncompressed_bytes': total})
        except Exception as exc:  # ZIP 格式/CRC/压缩方式/读取错误统一为 CORRUPT。
            result['integrity'] = 'CORRUPT'
            result['error'] = str(exc)
        return result

    def _inspect_artifact(self, row: sqlite3.Row) -> Dict[str, Any]:
        path = row['path']
        if row['type'] == 'BACKUP' or path.lower().endswith('.zip'):
            return self._inspect_zip(path)
        result: Dict[str, Any] = {'exists': 0, 'size_bytes': None,
                                  'integrity': 'MISSING', 'member_count': None,
                                  'uncompressed_bytes': None}
        try:
            stat = os.stat(path)
        except OSError:
            return result
        result['exists'] = 1
        result['size_bytes'] = int(stat.st_size)
        result['integrity'] = 'VALID' if os.path.isfile(path) else 'CORRUPT'
        return result

    def _refresh_artifacts(self) -> None:
        db = self._db()
        rows = db.execute('SELECT * FROM artifacts').fetchall()
        for row in rows:
            inspected = self._inspect_artifact(row)
            forced = self._artifact_errors.get(row['artifact_id'])
            if forced:
                inspected['integrity'] = 'CORRUPT'
                inspected['error'] = forced
            source = db.execute('SELECT sha256, missing FROM source_files '
                                'WHERE path=?', (row['path'],)).fetchone()
            sha256 = source['sha256'] if source and not source['missing'] else None
            db.execute(
                """
                UPDATE artifacts SET "exists"=?, size_bytes=?, sha256=?,
                    integrity=?, verified_at=?, member_count=?,
                    uncompressed_bytes=? WHERE artifact_id=?
                """,
                (inspected['exists'], inspected['size_bytes'], sha256,
                 inspected['integrity'], _now_iso(), inspected['member_count'],
                 inspected['uncompressed_bytes'], row['artifact_id']),
            )

    def _refresh_run_aggregates(self) -> None:
        db = self._db()
        runs = db.execute('SELECT * FROM runs').fetchall()
        for run in runs:
            counts = db.execute(
                'SELECT COUNT(*) AS n, '
                'SUM(CASE WHEN satisfied=1 THEN 1 ELSE 0 END) AS removed, '
                'SUM(CASE WHEN satisfied=0 THEN 1 ELSE 0 END) AS partial, '
                'SUM(bytes) AS bytes, '
                'MAX(estimated) AS estimated FROM run_items WHERE run_id=?',
                (run['run_id'],),
            ).fetchone()
            values: Dict[str, Any] = {}
            if run['target_count'] is None:
                values['target_count'] = int(counts['n'] or 0)
            if run['fully_removed'] is None:
                values['fully_removed'] = int(counts['removed'] or 0)
            if run['partial'] is None:
                values['partial'] = int(counts['partial'] or 0)
            if run['target_bytes'] is None and counts['n']:
                values['target_bytes'] = int(counts['bytes'] or 0)
            if counts['estimated']:
                values['estimated'] = 1
            if values:
                self._upsert_run(dict(values, run_id=run['run_id']))

    def _refresh_backup_statuses(self) -> None:
        db = self._db()
        runs = db.execute('SELECT run_id, backup_path, backup_complete, '
                          'backup_status FROM runs WHERE backup_path IS NOT NULL'
                          ).fetchall()
        for run in runs:
            artifact = db.execute('SELECT integrity FROM artifacts WHERE path=?',
                                  (run['backup_path'],)).fetchone()
            integrity = artifact['integrity'] if artifact else 'MISSING'
            if integrity == 'MISSING':
                status = 'MISSING'
            elif integrity == 'CORRUPT':
                status = 'CORRUPT'
            elif run['backup_complete'] is None:
                status = 'UNKNOWN'
            elif run['backup_complete']:
                status = 'COMPLETE'
            elif run['backup_status'] == 'SKIPPED_SPACE':
                status = 'SKIPPED_SPACE'
            else:
                status = 'FAILED'
            db.execute('UPDATE runs SET backup_status=? WHERE run_id=?',
                       (status, run['run_id']))

    def _refresh_source_signatures(self) -> None:
        db = self._db()
        grouped: Dict[str, List[str]] = {}
        rows = db.execute('SELECT run_id, path, signature, missing '
                          'FROM source_files WHERE run_id IS NOT NULL').fetchall()
        for row in rows:
            signature = 'MISSING' if row['missing'] else (row['signature'] or '')
            grouped.setdefault(row['run_id'], []).append(
                _path_key(row['path']) + '\t' + signature)
        for run_id, entries in grouped.items():
            digest = hashlib.sha256('\n'.join(sorted(entries)).encode(
                'utf-8', 'surrogatepass')).hexdigest()
            db.execute('UPDATE runs SET source_signature=? WHERE run_id=?',
                       (digest, run_id))

    # --------------------------------------------------------------- 查询 API

    @staticmethod
    def _page_args(page: Any, page_size: Any) -> Tuple[int, int]:
        try:
            page_number = int(page)
            size = int(page_size)
        except (TypeError, ValueError, OverflowError) as exc:
            raise ValueError('page and page_size must be integers') from exc
        if page_number < 1 or size < 1:
            raise ValueError('page and page_size must be positive')
        return page_number, size

    @staticmethod
    def _row_to_run(row: sqlite3.Row) -> Dict[str, Any]:
        try:
            scope = json.loads(row['scope_json'])
        except (TypeError, ValueError):
            scope = []
        if not isinstance(scope, list):
            scope = []
        backup_complete = row['backup_complete']
        return {
            'run_id': row['run_id'],
            'parent_run_id': row['parent_run_id'],
            'kind': row['kind'],
            'schema_version': row['schema_version'],
            'started_at': row['started_at'],
            'finished_at': row['finished_at'],
            'status': row['status'],
            'scope': scope,
            'drive': scope[0] if len(scope) == 1 else '',
            'requested_count': row['requested_count'],
            'target_count': row['target_count'],
            'fully_removed': row['fully_removed'],
            'partial': row['partial'],
            'target_bytes': row['target_bytes'],
            'effective_bytes': row['effective_bytes'],
            'free_before_bytes': row['free_before_bytes'],
            'free_after_bytes': row['free_after_bytes'],
            'observed_gain_bytes': row['observed_gain_bytes'],
            'manifest_path': row['manifest_path'],
            'result_path': row['result_path'],
            'log_path': row['log_path'],
            'backup_status': row['backup_status'],
            'backup_path': row['backup_path'],
            'backup_complete': None if backup_complete is None else bool(backup_complete),
            'source_signature': row['source_signature'],
            'imported_at': row['imported_at'],
            'estimated': bool(row['estimated']),
        }

    def list_runs(self, keyword: str = '', drive: str = 'ALL',
                  status: str = 'ALL', backup_status: str = 'ALL',
                  page: int = 1, page_size: int = 50) -> Dict[str, Any]:
        with self._lock:
            self.ensure_schema()
            page_number, size = self._page_args(page, page_size)
            db = self._db()
            conditions = ['r.parent_run_id IS NULL']
            params: List[Any] = []

            keyword_text = str(keyword or '').strip()
            if keyword_text:
                escaped = keyword_text.replace('\\', '\\\\').replace('%', '\\%') \
                    .replace('_', '\\_')
                pattern = '%' + escaped + '%'
                params.extend([pattern] * 9)
                conditions.append(
                    "("
                    "lower(r.run_id) LIKE lower(?) ESCAPE '\\' OR "
                    "lower(r.status) LIKE lower(?) ESCAPE '\\' OR "
                    "lower(COALESCE(r.manifest_path,'')) LIKE lower(?) ESCAPE '\\' OR "
                    "lower(COALESCE(r.result_path,'')) LIKE lower(?) ESCAPE '\\' OR "
                    "lower(COALESCE(r.log_path,'')) LIKE lower(?) ESCAPE '\\' OR "
                    "lower(COALESCE(r.backup_path,'')) LIKE lower(?) ESCAPE '\\' OR "
                    "EXISTS (SELECT 1 FROM run_items i WHERE i.run_id=r.run_id "
                    "AND lower(i.path) LIKE lower(?) ESCAPE '\\') OR "
                    "EXISTS (SELECT 1 FROM artifacts a WHERE a.run_id=r.run_id "
                    "AND lower(a.path) LIKE lower(?) ESCAPE '\\') OR "
                    "EXISTS (SELECT 1 FROM runs c JOIN run_items ci "
                    "ON ci.run_id=c.run_id WHERE c.parent_run_id=r.run_id "
                    "AND lower(ci.path) LIKE lower(?) ESCAPE '\\')"
                    ")"
                )

            drive_text = str(drive or 'ALL').strip()
            if drive_text.upper() != 'ALL':
                normalized = _normalize_drive(drive_text)
                if not normalized:
                    return {'runs': [], 'total': 0, 'page': page_number,
                            'page_size': size, 'total_pages': 0}
                params.append(_json_text(normalized))
                params.append(normalized)
                conditions.append(
                    "(instr(r.scope_json, ?) > 0 OR EXISTS (SELECT 1 "
                    "FROM run_items i WHERE i.run_id=r.run_id AND i.drive=?))"
                )

            status_text = str(status or 'ALL').strip().upper()
            if status_text != 'ALL':
                params.append(status_text)
                conditions.append('r.status=?')
            backup_text = str(backup_status or 'ALL').strip().upper()
            if backup_text != 'ALL':
                params.append(backup_text)
                conditions.append('r.backup_status=?')

            where = ' AND '.join(conditions)
            total = db.execute('SELECT COUNT(*) FROM runs r WHERE ' + where,
                               params).fetchone()[0]
            total_pages = (int(total) + size - 1) // size
            offset = (page_number - 1) * size
            rows = db.execute(
                'SELECT r.* FROM runs r WHERE ' + where +
                " ORDER BY COALESCE(r.finished_at, r.started_at, '') DESC, "
                'r.run_id DESC LIMIT ? OFFSET ?',
                params + [size, offset],
            ).fetchall()
            return {
                'runs': [self._row_to_run(row) for row in rows],
                'total': int(total),
                'page': page_number,
                'page_size': size,
                'total_pages': total_pages,
            }

    def get_run(self, run_id: str) -> Optional[Dict[str, Any]]:
        with self._lock:
            self.ensure_schema()
            db = self._db()
            row = db.execute('SELECT * FROM runs WHERE run_id=?',
                             (run_id,)).fetchone()
            if row is None:
                return None
            items = []
            for item in db.execute('SELECT * FROM run_items WHERE run_id=? '
                                   'ORDER BY item_id', (run_id,)).fetchall():
                try:
                    errors = json.loads(item['errors_json']) \
                        if item['errors_json'] is not None else None
                except (TypeError, ValueError):
                    errors = item['errors_json']
                items.append({
                    'item_id': item['item_id'],
                    'run_id': item['run_id'],
                    'drive': item['drive'],
                    'path': item['path'],
                    'tier': item['tier'],
                    'action': item['action'],
                    'bytes': item['bytes'],
                    'estimated': bool(item['estimated']),
                    'before': None if item['before'] is None else bool(item['before']),
                    'after': None if item['after'] is None else bool(item['after']),
                    'satisfied': None if item['satisfied'] is None else bool(item['satisfied']),
                    'removed': item['removed'],
                    'remaining': item['remaining'],
                    'errors': errors,
                    'errors_json': item['errors_json'],
                    'backup_id': item['backup_id'],
                })
            artifacts = []
            for artifact in db.execute(
                    'SELECT * FROM artifacts WHERE run_id=? ORDER BY type, path',
                    (run_id,)).fetchall():
                artifacts.append({
                    'artifact_id': artifact['artifact_id'],
                    'run_id': artifact['run_id'],
                    'type': artifact['type'],
                    'path': artifact['path'],
                    'exists': bool(artifact['exists']),
                    'size_bytes': artifact['size_bytes'],
                    'sha256': artifact['sha256'],
                    'integrity': artifact['integrity'],
                    'verified_at': artifact['verified_at'],
                    'member_count': artifact['member_count'],
                    'uncompressed_bytes': artifact['uncompressed_bytes'],
                })
            children = [self._row_to_run(child) for child in db.execute(
                'SELECT * FROM runs WHERE parent_run_id=? '
                "ORDER BY COALESCE(started_at,'') ASC, run_id ASC", (run_id,)
            ).fetchall()]
            return {'run': self._row_to_run(row), 'items': items,
                    'artifacts': artifacts, 'children': children}


if __name__ == '__main__':
    # 便于手工检查；正式服务由调用方管理数据库生命周期。
    import argparse

    parser = argparse.ArgumentParser(description='DiskGuard history index')
    parser.add_argument('data_dir')
    args = parser.parse_args()
    store = HistoryStore(args.data_dir)
    try:
        print(_json_text(store.import_all()))
        print(_json_text(store.list_runs()))
    finally:
        store.close()
