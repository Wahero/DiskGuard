#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""devcache 隔離回歸測試；所有專案、標記與連結都位於暫存目錄。"""
import os
import sys
import tempfile
import unittest
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import devcache


EXPECTED_MARKERS = {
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
    'bin': ('sample.csproj', 'sample.sln'),
    'obj': ('sample.csproj', 'sample.sln'),
    'vendor': ('composer.json', 'go.mod'),
}


class DevCacheTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix='dg-devcache-',
                                                dir=os.environ.get('TEMP'))
        self.addCleanup(self.temp.cleanup)
        self.root = self.temp.name

    def _write(self, path):
        with open(path, 'w', encoding='utf-8') as stream:
            stream.write('test marker\n')

    def _project(self, cache_name, markers=()):
        project = tempfile.mkdtemp(prefix='project-', dir=self.root)
        os.mkdir(os.path.join(project, cache_name))
        for marker in markers:
            self._write(os.path.join(project, marker))
        return project

    def _symlink(self, target, link, is_dir):
        try:
            os.symlink(target, link, target_is_directory=is_dir)
        except (OSError, NotImplementedError) as exc:
            self.skipTest('symlink creation not permitted: %s' % exc)

    def test_supported_kinds_are_unique_and_complete(self):
        self.assertIsInstance(devcache.SUPPORTED_KINDS, tuple)
        self.assertEqual(len(devcache.SUPPORTED_KINDS),
                         len(set(devcache.SUPPORTED_KINDS)))
        self.assertEqual(set(devcache.SUPPORTED_KINDS), set(EXPECTED_MARKERS))

    def test_every_kind_accepts_each_of_its_markers(self):
        for kind, markers in EXPECTED_MARKERS.items():
            for marker in markers:
                with self.subTest(kind=kind, marker=marker):
                    project = self._project(kind, (marker,))
                    self.assertEqual(devcache.cache_kind(project, kind), kind)

    def test_every_kind_requires_a_project_marker(self):
        for kind in EXPECTED_MARKERS:
            with self.subTest(kind=kind):
                project = self._project(kind)
                self.assertIsNone(devcache.cache_kind(project, kind))

    def test_unrelated_markers_do_not_qualify(self):
        cases = (
            ('dist', ('package.json', 'Cargo.toml', 'build.gradle')),
            ('build', ('package.json', 'package-lock.json', 'Cargo.toml')),
            ('node_modules', ('Cargo.toml', 'requirements.txt')),
            ('target', ('package.json', 'build.gradle')),
            ('.next', ('package-lock.json', 'yarn.lock', 'pnpm-lock.yaml')),
            ('.gradle', ('Cargo.toml', 'composer.json')),
            ('bin', ('package.json', 'go.mod')),
            ('vendor', ('package.json', 'Cargo.toml')),
        )
        for kind, markers in cases:
            with self.subTest(kind=kind):
                project = self._project(kind, markers)
                self.assertIsNone(devcache.cache_kind(project, kind))

    def test_markers_must_be_regular_files_in_the_direct_parent(self):
        project = self._project('node_modules')
        os.mkdir(os.path.join(project, 'package.json'))
        self.assertIsNone(devcache.cache_kind(project, 'node_modules'))

        project = self._project('bin')
        os.mkdir(os.path.join(project, 'sample.csproj'))
        self.assertIsNone(devcache.cache_kind(project, 'bin'))

        project = self._project('node_modules')
        self._write(os.path.join(project, 'node_modules', 'package.json'))
        self.assertIsNone(devcache.cache_kind(project, 'node_modules'))

        ancestor = tempfile.mkdtemp(prefix='ancestor-', dir=self.root)
        self._write(os.path.join(ancestor, 'package.json'))
        nested = os.path.join(ancestor, 'nested')
        os.makedirs(os.path.join(nested, 'node_modules'))
        self.assertIsNone(devcache.cache_kind(nested, 'node_modules'))

        project = self._project('target')
        nested_markers = os.path.join(project, 'metadata')
        os.mkdir(nested_markers)
        self._write(os.path.join(nested_markers, 'Cargo.toml'))
        self.assertIsNone(devcache.cache_kind(project, 'target'))

    def test_directory_names_are_case_insensitive(self):
        for kind in EXPECTED_MARKERS:
            with self.subTest(kind=kind):
                upper_name = kind.upper()
                project = self._project(upper_name, EXPECTED_MARKERS[kind][:1])
                self.assertEqual(devcache.cache_kind(project, upper_name), kind)

    def test_multiple_project_types_are_classified_by_directory_name(self):
        markers = {
            'package.json', 'package-lock.json', 'yarn.lock', 'pnpm-lock.yaml',
            'pyproject.toml', 'requirements.txt', 'setup.py', 'Pipfile',
            'Cargo.toml', 'Cargo.lock', 'build.gradle', 'settings.gradle',
            'sample.csproj', 'sample.sln', 'composer.json', 'go.mod',
        }
        project = tempfile.mkdtemp(prefix='mixed-', dir=self.root)
        for kind in EXPECTED_MARKERS:
            os.mkdir(os.path.join(project, kind))
        os.mkdir(os.path.join(project, 'dist'))
        for marker in markers:
            self._write(os.path.join(project, marker))
        for kind in EXPECTED_MARKERS:
            with self.subTest(kind=kind):
                self.assertEqual(devcache.cache_kind(project, kind), kind)
        self.assertIsNone(devcache.cache_kind(project, 'dist'))

    def test_describe_is_traditional_chinese_and_conservative(self):
        for kind in devcache.SUPPORTED_KINDS:
            with self.subTest(kind=kind):
                text = devcache.describe(kind)
                self.assertIn('可重建', text)
                self.assertIn('B 級', text)
                self.assertIn('不預設勾選', text)
                self.assertIn(kind, text)
        self.assertEqual(devcache.describe('NODE_MODULES'),
                         devcache.describe('node_modules'))
        unknown = devcache.describe('not-a-cache')
        self.assertIn('不視為可重建', unknown)
        self.assertIn('不預設勾選', unknown)
        self.assertEqual(devcache.describe(None), unknown)

    def test_invalid_and_abnormal_paths_return_none(self):
        project = self._project('node_modules', ('package.json',))
        invalid_parents = (None, '', 123, object(), '\x00bad',
                           os.path.join(self.root, 'missing'))
        for parent in invalid_parents:
            with self.subTest(parent=parent):
                self.assertIsNone(devcache.cache_kind(parent, 'node_modules'))

        parent_file = os.path.join(self.root, 'not-a-directory')
        self._write(parent_file)
        self.assertIsNone(devcache.cache_kind(parent_file, 'node_modules'))

        invalid_names = (None, '', 123, object(), '\x00bad', '.', '..',
                         'node_modules/child', 'node_modules\\child',
                         os.path.join(self.root, 'node_modules'))
        for name in invalid_names:
            with self.subTest(name=name):
                self.assertIsNone(devcache.cache_kind(project, name))

        missing = self._project('target', ('Cargo.toml',))
        os.rmdir(os.path.join(missing, 'target'))
        self.assertIsNone(devcache.cache_kind(missing, 'target'))
        self._write(os.path.join(missing, 'target'))
        self.assertIsNone(devcache.cache_kind(missing, 'target'))

        with mock.patch.object(devcache.os, 'lstat',
                               side_effect=PermissionError('denied')):
            self.assertIsNone(devcache.cache_kind(project, 'node_modules'))

        project = self._project('bin', ('sample.csproj',))
        with mock.patch.object(devcache.os, 'scandir',
                               side_effect=PermissionError('denied')):
            self.assertIsNone(devcache.cache_kind(project, 'bin'))

    def test_symlinked_caches_parents_and_markers_are_rejected(self):
        real_project = self._project('node_modules', ('package.json',))

        holder = tempfile.mkdtemp(prefix='linked-cache-', dir=self.root)
        self._write(os.path.join(holder, 'package.json'))
        self._symlink(os.path.join(real_project, 'node_modules'),
                      os.path.join(holder, 'node_modules'), True)
        self.assertIsNone(devcache.cache_kind(holder, 'node_modules'))

        parent_link = os.path.join(self.root, 'linked-project')
        self._symlink(real_project, parent_link, True)
        self.assertIsNone(devcache.cache_kind(parent_link, 'node_modules'))

        for kind, marker in (('node_modules', 'package.json'),
                             ('bin', 'sample.csproj')):
            with self.subTest(kind=kind, marker=marker):
                project = self._project(kind)
                outside = os.path.join(self.root, 'outside-' + kind)
                os.mkdir(outside)
                target = os.path.join(outside, marker)
                self._write(target)
                self._symlink(target, os.path.join(project, marker), False)
                self.assertIsNone(devcache.cache_kind(project, kind))

    def test_windows_reparse_attribute_is_rejected(self):
        project = self._project('node_modules', ('package.json',))
        candidate = os.path.join(project, 'node_modules')
        original_lstat = os.lstat

        def fake_lstat(path):
            result = original_lstat(path)
            if os.path.normcase(os.path.abspath(path)) == \
                    os.path.normcase(os.path.abspath(candidate)):
                return mock.Mock(
                    st_mode=result.st_mode,
                    st_file_attributes=result.st_file_attributes | 0x400)
            return result

        with mock.patch.object(devcache.os, 'lstat', side_effect=fake_lstat):
            self.assertIsNone(devcache.cache_kind(project, 'node_modules'))


if __name__ == '__main__':
    unittest.main(verbosity=2)
