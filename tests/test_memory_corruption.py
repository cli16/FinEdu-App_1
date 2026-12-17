import os
import sqlite3
import tempfile
import unittest
from contextlib import closing
from pathlib import Path
from unittest.mock import patch

import httpx

from backend.accounts import AccountStore
from backend.api import SECRET_ENV, create_app
from backend.memory import (ERR_LIMIT, ERR_NOT_FOUND, MSG_DELETED, MSG_MERGED, MemoryClient, MemoryFailure,
                            MemoryMCPServer)
from backend.vault import Vault, dpapi
from backend.workspace import Grade, Workspace

DAMAGED = b'\x00damaged-ciphertext' * 4


def insert_corrupt_memory(store, memory_id='mem_corrupt01', seq=999):
    store.path.parent.mkdir(parents=True, exist_ok=True)
    with closing(sqlite3.connect(store.path)) as db, db:
        db.execute('INSERT INTO memories(id, data, updated_at, created_at, seq) VALUES (?,?,?,?,?)',
                   (memory_id, DAMAGED, '2026-01-01T00:00:00.000+08:00', '2026-01-01T00:00:00.000+08:00', seq))


class CorruptMemoryTests(unittest.TestCase):
    def test_corrupt_memory_row_does_not_block_others(self):
        with tempfile.TemporaryDirectory() as folder:
            store = Workspace(Path(folder), b'corrupt-salt')
            client = MemoryClient(MemoryMCPServer(store))
            first = client.remember('preference', '先看例题再总结。', subject='学习方法')
            second = client.remember('weakness', '通分容易漏乘。', subject='数学')
            insert_corrupt_memory(store)
            with self.assertLogs('backend.workspace', level='WARNING') as logs:
                listed = client.recall()
            self.assertEqual((listed['total'], listed['returned'], listed['corrupt']), (2, 2, 1))
            self.assertEqual({entry['id'] for entry in listed['entries']},
                             {first['entry']['id'], second['entry']['id']})
            self.assertTrue(any('mem_corrupt01' in line and 'could not be read' in line for line in logs.output))
            # Filters only match healthy entries and still report the stored damage.
            filtered = client.recall(kind='goal')
            self.assertEqual((filtered['total'], filtered['entries'], filtered['corrupt']), (0, [], 1))
            loaded = store.load_memories()
            self.assertEqual((len(loaded), loaded.corrupt), (2, 1))

    def test_corrupt_memory_row_can_be_deleted(self):
        with tempfile.TemporaryDirectory() as folder:
            store = Workspace(Path(folder), b'corrupt-salt')
            client = MemoryClient(MemoryMCPServer(store))
            healthy = client.remember('note', '健康记忆一')
            other = client.remember('note', '健康记忆二')
            insert_corrupt_memory(store, 'mem_damaged')
            # A healthy entry can still be deleted while the damaged row is present.
            healthy_removed = client.forget(healthy['entry']['id'])
            self.assertEqual(healthy_removed['removed']['id'], healthy['entry']['id'])
            self.assertEqual(client.recall()['total'], 1)
            # The damaged row itself is removed by id without decrypting its content.
            with self.assertLogs('backend.workspace', level='WARNING'):
                removed = client.forget('mem_damaged')
            self.assertTrue(removed['ok'])
            self.assertEqual((removed['removed']['id'], removed['message']), ('mem_damaged', MSG_DELETED))
            with closing(sqlite3.connect(store.path)) as db:
                ids = {row[0] for row in db.execute('SELECT id FROM memories')}
            self.assertEqual(ids, {other['entry']['id']})
            after = client.recall()
            self.assertEqual((after['total'], after['corrupt']), (1, 0))
            with self.assertRaisesRegex(MemoryFailure, ERR_NOT_FOUND):
                client.forget('mem_damaged')
            self.assertIsNone(store.delete_memory('mem_damaged'))

    def test_remember_and_overview_survive_corrupt_row(self):
        with tempfile.TemporaryDirectory() as folder:
            store = Workspace(Path(folder), b'corrupt-salt')
            client = MemoryClient(MemoryMCPServer(store))
            client.remember('weakness', '移项时符号容易出错。', subject='数学')
            insert_corrupt_memory(store)
            created = client.remember('goal', '期末数学 90 分。', subject='数学', tags=['目标'])
            self.assertTrue(created['created'])
            merged = client.remember('weakness', '  移项时符号容易出错。  ', subject='数学', evidence='第2轮')
            self.assertEqual(merged['message'], MSG_MERGED)
            overview = client.overview()
            self.assertEqual((overview['total'], overview['corrupt']), (2, 1))
            self.assertEqual((overview['byKind']['weakness'], overview['byKind']['goal']), (1, 1))
            self.assertEqual(overview['bySubject'], {'数学': 2})
            # Healthy memories still fill all 200 usable slots; a damaged row consumes none.
            with self.assertLogs('backend.workspace', level='WARNING'):
                for number in range(198):
                    client.remember('note', f'条目 {number}')
            self.assertEqual(client.overview()['total'], 200)
            with self.assertRaisesRegex(MemoryFailure, ERR_LIMIT):
                client.remember('note', '第 201 条健康记忆')
            self.assertEqual((client.overview()['total'], client.overview()['corrupt']), (200, 1))

    def test_corrupt_round_row_does_not_break_snapshot(self):
        with tempfile.TemporaryDirectory() as folder:
            store = Workspace(Path(folder), b'round-salt')
            grade = Grade(score=80, topics=['代数'], mistakes=['漏乘常数'])
            for index in range(1, 4):
                self.assertEqual(store.append(f'job-{index}', grade, f'反馈 {index}'), index)
            store.publish(2, '旧评价')
            store.publish(4, '坏报告')
            with closing(sqlite3.connect(store.path)) as db, db:
                db.execute('UPDATE rounds SET data=? WHERE n=2', (DAMAGED,))
                db.execute('UPDATE reports SET data=? WHERE n=4', (DAMAGED,))
            with self.assertLogs('backend.workspace', level='WARNING') as logs:
                data = store.snapshot()
            self.assertEqual(data['total'], 3)
            self.assertEqual([row['number'] for row in data['rounds']], [1, 3])
            self.assertEqual((data['report'], data['reportEnd']), ('旧评价', 2))
            self.assertEqual(data['corrupt'], 2)
            self.assertTrue(any('round 2' in line for line in logs.output))
            self.assertTrue(any('report 4' in line for line in logs.output))
            # A fully damaged workspace still produces an empty snapshot instead of failing.
            with closing(sqlite3.connect(store.path)) as db, db:
                db.execute('DELETE FROM reports WHERE n=2')
            with self.assertLogs('backend.workspace', level='WARNING'):
                empty = store.snapshot()
            self.assertEqual((empty['report'], empty['reportEnd'], empty['corrupt']), ('', 0, 2))


class CorruptWorkspaceApiTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)

        async def provider(request):
            if request.url.path == '/models':
                return httpx.Response(200, json={'data': [{
                    'id': 'mock', 'input_modalities': ['text'], 'output_modalities': ['text']}]})
            return httpx.Response(200, json={'choices': [{'finish_reason': 'stop',
                                                         'message': {'content': '好的', 'reasoning_content': 'x'}}]})

        api = create_app('test', Vault(self.root / 'test.dpapi'), httpx.MockTransport(provider),
                         AccountStore(self.root / 'account.sqlite3'))
        self.lifespan = api.router.lifespan_context(api)
        await self.lifespan.__aenter__()
        self.client = httpx.AsyncClient(base_url='http://test', transport=httpx.ASGITransport(app=api),
                                        headers={'X-FinEdu-Session': 'test'})
        with patch.dict(os.environ, {SECRET_ENV: 'sk-unit-test-only'}):
            response = await self.client.post('/auth/login?username=student',
                                              content=dpapi('student'.encode('utf-16-le'), decrypt=False))
        self.client.headers['X-FinEdu-Auth'] = response.json()['token']

    async def asyncTearDown(self):
        await self.client.aclose()
        await self.lifespan.__aexit__(None, None, None)

    async def test_corrupt_rows_stay_visible_and_removable_over_http(self):
        listed = await self.client.get('/workspace/memories')
        self.assertEqual((listed.status_code, listed.json()['total'], listed.json()['corrupt']), (200, 0, 0))
        # A first read does not create the database, so set up the workspace schema and damaged rows.
        db_path = self.root / 'workspaces' / 'student' / 'learning.sqlite3'
        db_path.parent.mkdir(parents=True, exist_ok=True)
        with closing(sqlite3.connect(db_path)) as db, db:
            db.execute('CREATE TABLE rounds (n INTEGER PRIMARY KEY, job TEXT UNIQUE, data BLOB)')
            db.execute('CREATE TABLE reports (n INTEGER PRIMARY KEY, data BLOB)')
            db.execute('CREATE TABLE notes (id INTEGER PRIMARY KEY, data BLOB)')
            db.execute('CREATE TABLE memories (id TEXT PRIMARY KEY, data BLOB NOT NULL, '
                       'updated_at TEXT NOT NULL, created_at TEXT NOT NULL, seq INTEGER NOT NULL)')
            db.execute('CREATE TABLE meta (key TEXT PRIMARY KEY, value TEXT NOT NULL)')
            db.execute('INSERT INTO memories(id, data, updated_at, created_at, seq) VALUES (?,?,?,?,?)',
                       ('mem_corrupt01', DAMAGED, '2026-01-01T00:00:00.000+08:00',
                        '2026-01-01T00:00:00.000+08:00', 1))
            db.execute('INSERT INTO rounds(n, job, data) VALUES (1, ?, ?)', ('job-1', DAMAGED))
            db.execute('INSERT INTO reports(n, data) VALUES (1, ?)', (DAMAGED,))
        with self.assertLogs('backend.workspace', level='WARNING'):
            listed = await self.client.get('/workspace/memories')
        self.assertEqual((listed.status_code, listed.json()['total'], listed.json()['corrupt']), (200, 0, 1))
        with self.assertLogs('backend.workspace', level='WARNING'):
            snapshot = await self.client.get('/workspace')
        body = snapshot.json()
        self.assertEqual((snapshot.status_code, body['total'], body['rounds'], body['report'],
                          body['reportEnd'], body['corrupt']), (200, 1, [], '', 0, 2))
        with self.assertLogs('backend.workspace', level='WARNING'):
            removed = await self.client.delete('/workspace/memories/mem_corrupt01')
        self.assertEqual((removed.status_code, removed.json()['ok'],
                          removed.json()['removed']['id']), (200, True, 'mem_corrupt01'))
        self.assertEqual((await self.client.get('/workspace/memories')).json()['corrupt'], 0)
