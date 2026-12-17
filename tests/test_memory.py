import asyncio
import json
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
from backend.memory import (DEFAULT_LIMIT, ERR_CONTENT_EMPTY, ERR_CONTENT_LONG, ERR_DELETE, ERR_EVIDENCE,
                            ERR_ID, ERR_INTERNAL, ERR_KIND, ERR_LIMIT, ERR_LIMIT_ARG, ERR_NOT_FOUND, ERR_QUERY,
                            ERR_READ, ERR_SAVE, ERR_SOURCE, ERR_SUBJECT, ERR_TAG_LONG, ERR_TAGS_FORMAT,
                            ERR_TAGS_MANY, MSG_CREATED, MSG_MERGED, MSG_UPDATED, PROMPT_CHARS, PROMPT_CONTENT,
                            SOURCES, TOOL_SOURCES, MemoryClient, MemoryFailure, MemoryMCPServer, MemoryStore,
                            StorageFailure, build_memory_prompt, build_prompt_memory, record_model_memories,
                            record_weaknesses, strip_memory_markers)
from backend.vault import Vault, dpapi
from backend.workspace import Grade, Workspace


def rpc(server, method, params=None, request_id=1, **extra):
    message = {'jsonrpc': '2.0', 'id': request_id, 'method': method, **extra}
    if params is not None:
        message['params'] = params
    return server.handle(message)


class MemoryStoreTests(unittest.TestCase):
    def test_workspace_roundtrip_survives_reopen_and_seals_plaintext(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            store = Workspace(root, b'unit-test-salt')
            client = MemoryClient(MemoryMCPServer(store))
            created = client.remember('preference', '先给提示，再讲完整步骤。', subject='学习方法',
                                      tags=['习惯', '习惯'], evidence='用户原话')
            self.assertEqual(created['message'], MSG_CREATED)
            self.assertTrue(created['created'])
            entry = created['entry']
            self.assertEqual(entry['kindLabel'], '偏好')
            self.assertEqual(entry['source'], '学习记忆')
            self.assertEqual(entry['tags'], ['习惯'])
            self.assertEqual(entry['subject'], '学习方法')
            reopened = MemoryClient(MemoryMCPServer(Workspace(root, b'unit-test-salt')))
            listed = reopened.recall()
            self.assertEqual((listed['total'], listed['returned']), (1, 1))
            self.assertEqual(listed['entries'][0]['content'], '先给提示，再讲完整步骤。')
            raw = store.path.read_bytes()
            for plain in ('先给提示，再讲完整步骤。', '学习方法', '用户原话'):
                self.assertNotIn(plain.encode(), raw)

    def test_remember_dedupe_update_and_validation(self):
        store = MemoryStore()
        client = MemoryClient(MemoryMCPServer(store))
        first = client.remember('weakness', '移项时符号容易出错。', subject='数学')
        again = client.remember('weakness', '  移项时符号容易出错。  ', subject=' 数学 ', tags=['错题'], evidence='第2轮')
        self.assertEqual(again['message'], MSG_MERGED)
        self.assertEqual(again['entry']['id'], first['entry']['id'])
        self.assertEqual(again['entry']['tags'], ['错题'])
        self.assertEqual(again['entry']['evidence'], '第2轮')
        updated = client.remember('goal', '期末数学 90 分。', memory_id=first['entry']['id'])
        self.assertEqual(updated['message'], MSG_UPDATED)
        self.assertEqual(updated['entry']['kindLabel'], '目标')
        with self.assertRaisesRegex(MemoryFailure, ERR_NOT_FOUND):
            client.remember('note', 'x', memory_id='mem_missing')
        for kind in ('', None, 'todo'):
            with self.assertRaisesRegex(MemoryFailure, ERR_KIND):
                client.remember(kind, 'x')
        with self.assertRaisesRegex(MemoryFailure, ERR_CONTENT_EMPTY):
            client.remember('note', '   ')
        with self.assertRaisesRegex(MemoryFailure, ERR_CONTENT_LONG):
            client.remember('note', 'a' * 1001)
        with self.assertRaisesRegex(MemoryFailure, ERR_SUBJECT):
            client.remember('note', 'x', subject='b' * 61)
        with self.assertRaisesRegex(MemoryFailure, ERR_EVIDENCE):
            client.remember('note', 'x', evidence='c' * 501)
        with self.assertRaisesRegex(MemoryFailure, ERR_TAGS_FORMAT):
            client.call('remember', {'kind': 'note', 'content': 'x', 'tags': 'not-a-list'})
        with self.assertRaisesRegex(MemoryFailure, ERR_TAGS_MANY):
            client.remember('note', 'x', tags=[f't{i}' for i in range(11)])
        with self.assertRaisesRegex(MemoryFailure, ERR_TAG_LONG):
            client.remember('note', 'x', tags=['t' * 31])
        with self.assertRaisesRegex(MemoryFailure, ERR_SOURCE):
            client.call('remember', {'kind': 'note', 'content': 'x', 'source': '未知'})
        with self.assertRaisesRegex(MemoryFailure, ERR_ID):
            client.call('remember', {'kind': 'note', 'content': 'x', 'id': '  '})
        for number in range(199):
            client.remember('note', f'条目 {number}')
        with self.assertRaisesRegex(MemoryFailure, ERR_LIMIT):
            client.remember('note', '第 201 条')

    def test_recall_filters_query_order_and_limits(self):
        store = MemoryStore()
        client = MemoryClient(MemoryMCPServer(store))
        a = client.remember('weakness', '分数加减法容易忘记通分。', subject='数学', tags=['计算'])
        b = client.remember('preference', '喜欢用图形帮助理解。', subject='数学')
        c = client.remember('goal', '本周背完 30 个英语单词。', subject='英语')
        all_entries = client.recall()['entries']
        self.assertEqual({e['id'] for e in all_entries}, {a['entry']['id'], b['entry']['id'], c['entry']['id']})
        self.assertEqual(client.recall(subject=' 数学 ')['total'], 2)
        self.assertEqual(client.recall(kind='goal')['entries'][0]['content'], '本周背完 30 个英语单词。')
        hits = client.recall(query='数学 通分')
        self.assertEqual(hits['total'], 1)
        self.assertEqual(hits['entries'][0]['id'], a['entry']['id'])
        self.assertEqual(client.recall(query='通分 英语')['total'], 0)
        self.assertEqual(client.recall(limit=1)['returned'], 1)
        with self.assertRaisesRegex(MemoryFailure, ERR_KIND):
            client.recall(kind='todo')
        for bad in (0, 201, '5', True, 2.5):
            with self.assertRaisesRegex(MemoryFailure, ERR_LIMIT_ARG):
                client.call('recall', {'limit': bad})
        with self.assertRaisesRegex(MemoryFailure, ERR_QUERY):
            client.call('recall', {'query': 5})
        self.assertEqual(client.recall()['returned'], 3)
        self.assertEqual(DEFAULT_LIMIT, 50)

    def test_forget_overview_and_storage_failures(self):
        store = MemoryStore()
        client = MemoryClient(MemoryMCPServer(store))
        a = client.remember('weakness', '几何辅助线不会画。', subject='几何')
        client.remember('preference', '先看例题。', subject='几何')
        overview = client.overview()
        self.assertEqual((overview['total'], overview['byKind']['weakness'], overview['byKind']['goal']), (2, 1, 0))
        self.assertEqual(overview['bySubject'], {'几何': 2})
        self.assertEqual(overview['recent'][0]['kindLabel'], '偏好')
        self.assertEqual(client.forget(a['entry']['id'])['message'], '已删除这条记忆。')
        self.assertEqual(client.recall()['total'], 1)
        with self.assertRaisesRegex(MemoryFailure, ERR_NOT_FOUND):
            client.forget(a['entry']['id'])
        store.fail = True
        with self.assertRaisesRegex(StorageFailure, ERR_READ):
            client.recall()
        with self.assertRaisesRegex(StorageFailure, ERR_SAVE):
            client.remember('note', 'x')
        with self.assertRaisesRegex(StorageFailure, ERR_DELETE):
            client.forget('mem_x')

    def test_protocol_initialize_notifications_batch_and_errors(self):
        server = MemoryMCPServer(MemoryStore())
        ok = rpc(server, 'initialize', {'protocolVersion': '2025-06-18', 'capabilities': {},
                                        'clientInfo': {'name': 'probe', 'version': '1'}})
        self.assertEqual(ok['result']['protocolVersion'], '2025-06-18')
        self.assertEqual(ok['result']['serverInfo']['name'], 'finedu-memory')
        self.assertIn('tools', ok['result']['capabilities'])
        self.assertIn('学习记忆', ok['result']['instructions'])
        older = rpc(server, 'initialize', {'protocolVersion': '2024-11-05'})
        self.assertEqual(older['result']['protocolVersion'], '2024-11-05')
        unknown_version = rpc(server, 'initialize', {'protocolVersion': '1999-01-01'})
        self.assertEqual(unknown_version['result']['protocolVersion'], '2025-06-18')
        self.assertIsNone(server.handle({'jsonrpc': '2.0', 'method': 'notifications/initialized'}))
        self.assertIsNone(server.handle({'jsonrpc': '2.0', 'method': 'notifications/cancelled',
                                         'params': {'requestId': 1}}))
        tools = rpc(server, 'tools/list')['result']['tools']
        self.assertEqual([t['name'] for t in tools], ['remember', 'recall', 'forget', 'overview'])
        self.assertEqual(rpc(server, 'resources/list')['result'], {'resources': []})
        self.assertEqual(rpc(server, 'prompts/list')['result'], {'prompts': []})
        self.assertEqual(rpc(server, 'ping')['result'], {})
        self.assertEqual(rpc(server, 'whatever')['error']['code'], -32601)
        self.assertEqual(rpc(server, 'tools/call', {'name': 'nope', 'arguments': {}})['error']['code'], -32602)
        self.assertEqual(json.loads(server.handle_line('{oops'))['error']['code'], -32700)
        self.assertEqual(server.handle({'jsonrpc': '2.0', 'id': 9, 'method': 'tools/call'})['error']['code'], -32602)
        batch = server.handle([{'jsonrpc': '2.0', 'id': 1, 'method': 'ping'},
                               {'jsonrpc': '2.0', 'method': 'notifications/initialized'},
                               {'jsonrpc': '2.0', 'id': 2, 'method': 'prompts/list'}])
        self.assertEqual([item.get('id') for item in batch], [1, 2])
        malformed = rpc(server, 'tools/call', {'name': 'remember', 'arguments': {'kind': 'note'}})
        self.assertTrue(malformed['result']['isError'])
        self.assertIn(ERR_CONTENT_EMPTY, malformed['result']['content'][0]['text'])

    def test_prompt_memory_priority_truncation_and_caps(self):
        entries = [
            dict(id='n1', kind='note', content='笔记'),
            dict(id='w1', kind='weakness', content='薄弱点'),
            dict(id='g1', kind='goal', content='目标'),
            dict(id='p1', kind='preference', content='偏好'),
        ]
        data = json.loads(build_prompt_memory(entries, report='上次评价', weak_topics=[['几何', '代数']]))
        self.assertEqual([item['内容'] for item in data['记忆条目']], ['偏好', '目标', '薄弱点', '笔记'])
        self.assertEqual(data['记忆条目'][0]['类型'], '偏好')
        self.assertEqual(data['最近评价'], '上次评价')
        self.assertEqual(data['有错题轮次的知识点'], [['几何', '代数']])
        # Nothing at all produces no block; a report/weak topics alone still produce one.
        self.assertEqual(build_prompt_memory([]), '')
        self.assertEqual(json.loads(build_prompt_memory([], weak_topics=[['几何']]))['记忆条目'], [])
        # Content is cut to PROMPT_CONTENT characters; the JSON block stays within PROMPT_CHARS.
        long = build_prompt_memory([dict(id='x', kind='preference', content='字' * 500)])
        self.assertIn('…', json.loads(long)['记忆条目'][0]['内容'])
        self.assertLessEqual(len(json.loads(long)['记忆条目'][0]['内容']), PROMPT_CONTENT + 1)
        many = build_prompt_memory([dict(id=f'n{i}', kind='preference', content=f'偏好 {i}') for i in range(40)])
        self.assertEqual(len(json.loads(many)['记忆条目']), 20)
        big = build_prompt_memory([dict(id=f'n{i}', kind='note', content='长' * 300) for i in range(20)])
        self.assertLessEqual(len(big), PROMPT_CHARS)
        self.assertLessEqual(len(json.loads(big)['记忆条目']), 20)

    def test_legacy_note_migrates_once_and_store_compatibility(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            store = Workspace(root, b'legacy-salt')
            store.path.parent.mkdir(parents=True, exist_ok=True)
            with closing(sqlite3.connect(store.path)) as db, db:
                db.execute('CREATE TABLE notes (id INTEGER PRIMARY KEY, data BLOB)')
                db.execute('INSERT INTO notes VALUES (1,?)',
                           (dpapi(json.dumps('旧版目标：每天复习 20 分钟', ensure_ascii=False).encode(),
                                  decrypt=False, entropy=store.entropy),))
            loaded = MemoryClient(MemoryMCPServer(store)).recall()['entries']
            self.assertEqual(len(loaded), 1)
            legacy = loaded[0]
            self.assertEqual((legacy['kind'], legacy['kindLabel'], legacy['source']), ('note', '笔记', '旧版学习记忆'))
            self.assertEqual(legacy['content'], '旧版目标：每天复习 20 分钟')
            self.assertEqual(store.load_memories()[0]['id'], legacy['id'])
            self.assertNotIn('note', store.snapshot())
            # Once migrated, a later note row is ignored because the marker is already set.
            with closing(sqlite3.connect(store.path)) as db, db:
                db.execute('UPDATE notes SET data=? WHERE id=1',
                           (dpapi(json.dumps('后来写的', ensure_ascii=False).encode(), decrypt=False,
                                  entropy=store.entropy),))
            self.assertEqual(len(store.load_memories()), 1)
            # Snapshot on an empty workspace carries no note field either.
            other = Workspace(root / 'fresh', b'salt')
            self.assertNotIn('note', other.snapshot())
            self.assertEqual(other.load_memories(), [])

    def test_migration_and_snapshot_on_first_access_do_not_conflict(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            store = Workspace(root, b'legacy-salt')
            store.path.parent.mkdir(parents=True, exist_ok=True)
            with closing(sqlite3.connect(store.path)) as db, db:
                db.execute('CREATE TABLE notes (id INTEGER PRIMARY KEY, data BLOB)')
                db.execute('INSERT INTO notes VALUES (1,?)',
                           (dpapi(json.dumps('旧版目标：每天复习 20 分钟', ensure_ascii=False).encode(),
                                  decrypt=False, entropy=store.entropy),))
            # Snapshot (GET /workspace) on the very first access must not fail because the
            # old-note migration left an implicit transaction open.
            self.assertEqual(store.snapshot()['total'], 0)
            loaded = store.load_memories()
            self.assertEqual([(entry['kind'], entry['source'], entry['content']) for entry in loaded],
                             [('note', '旧版学习记忆', '旧版目标：每天复习 20 分钟')])

    def test_damaged_legacy_note_is_retried_on_next_open(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            store = Workspace(root, b'legacy-salt')
            store.path.parent.mkdir(parents=True, exist_ok=True)
            with closing(sqlite3.connect(store.path)) as db, db:
                db.execute('CREATE TABLE notes (id INTEGER PRIMARY KEY, data BLOB)')
                db.execute('INSERT INTO notes VALUES (1,?)', (b'not a sealed blob',))
            # A note that cannot be decrypted is not discarded: the marker stays unwritten.
            self.assertEqual(store.load_memories(), [])
            with closing(sqlite3.connect(store.path)) as db, db:
                self.assertIsNone(db.execute("SELECT 1 FROM meta WHERE key='memory_schema'").fetchone())
                db.execute('UPDATE notes SET data=? WHERE id=1',
                           (dpapi(json.dumps('修好后的旧笔记', ensure_ascii=False).encode(), decrypt=False,
                                  entropy=store.entropy),))
            loaded = store.load_memories()
            self.assertEqual([(entry['content'], entry['source']) for entry in loaded],
                             [('修好后的旧笔记', '旧版学习记忆')])

    def test_auto_weakness_entries_and_prompt_builder(self):
        with tempfile.TemporaryDirectory() as folder:
            store = Workspace(Path(folder), b'auto-salt')
            grade = Grade(score=72.5, topics=['代数', '几何'], mistakes=['第 1 题：漏乘常数', '第 3 题：辅助线'])
            record_weaknesses(store, 2, grade)
            client = MemoryClient(MemoryMCPServer(store))
            listed = client.recall()
            self.assertEqual(listed['total'], 2)
            topics = {e['subject']: e for e in listed['entries']}
            self.assertEqual(set(topics), {'代数', '几何'})
            entry = topics['代数']
            self.assertEqual((entry['kind'], entry['kindLabel'], entry['source']), ('weakness', '薄弱点', '作业点评'))
            self.assertEqual(entry['tags'], ['错题'])
            self.assertIn('作业点评第 2 轮（72.5 分）：', entry['evidence'])
            self.assertIn('漏乘常数', entry['evidence'])
            # Recording the same missed topic again merges into the existing weakness.
            record_weaknesses(store, 4, Grade(score=80, topics=['代数'], mistakes=['第 2 题：符号错误']))
            self.assertEqual(store.load_memories()[0]['content'], topics['代数']['content'])
            merged = [e for e in store.load_memories() if e['subject'] == '代数']
            self.assertEqual(len(merged), 1)
            self.assertIn('第 4 轮', merged[0]['evidence'])
            self.assertEqual(len(merged[0]['tags']), 1)
            record_weaknesses(store, 5, Grade(score=90, topics=['代数'], mistakes=[]))
            prompt = json.loads(build_memory_prompt(store))
            self.assertEqual(len(prompt['记忆条目']), 2)
            self.assertEqual(prompt['记忆条目'][0]['类型'], '薄弱点')
            self.assertIn('代数', prompt['记忆条目'][0]['内容'])

    def test_strip_memory_markers_parses_valid_entries_and_removes_lines(self):
        marker = 'FINEDU_MEMORY:'
        answer = ('先讲结论。\n\n' + marker
                  + json.dumps({'kind': 'preference', 'content': ' 先给提示再给步骤 ', 'subject': ' 学习方法 ',
                                'tags': ['习惯', ' 习惯 ', '方法'], 'evidence': ' 原话 '}, ensure_ascii=False)
                  + '\n正文继续。\n' + '  ' + marker + json.dumps({'kind': 'weakness', 'content': '分配律容易漏乘'},
                                                                 ensure_ascii=False) + '\n')
        text, entries = strip_memory_markers(answer)
        self.assertEqual(text, '先讲结论。\n\n正文继续。')
        self.assertEqual(entries, [
            {'kind': 'preference', 'content': '先给提示再给步骤', 'subject': '学习方法',
             'tags': ['习惯', '方法'], 'evidence': '原话'},
            {'kind': 'weakness', 'content': '分配律容易漏乘', 'subject': '', 'tags': [], 'evidence': ''}])
        # A plain answer without a marker line is returned untouched.
        plain = '  普通回答\n\n\n保留空白  '
        self.assertEqual(strip_memory_markers(plain), (plain, []))
        # A marker that is not at the start of its line is plain text.
        inline = '正文 FINEDU_MEMORY: {"kind":"note","content":"x"} 同行'
        self.assertEqual(strip_memory_markers(inline), (inline, []))

    def test_strip_memory_markers_drops_invalid_entries_and_caps_at_five(self):
        marker = 'FINEDU_MEMORY:'
        bad = [
            marker + '{not json',
            marker + '[]',
            marker + json.dumps({'kind': 'todo', 'content': 'x'}, ensure_ascii=False),
            marker + json.dumps({'kind': 'note'}, ensure_ascii=False),
            marker + json.dumps({'kind': 'note', 'content': '   '}, ensure_ascii=False),
            marker + json.dumps({'kind': 'note', 'content': 'x' * 1001}, ensure_ascii=False),
            marker + json.dumps({'kind': 'note', 'content': 'x', 'subject': 's' * 61}, ensure_ascii=False),
            marker + json.dumps({'kind': 'note', 'content': 'x', 'evidence': 'e' * 501}, ensure_ascii=False),
            marker + json.dumps({'kind': 'note', 'content': 'x', 'tags': ['t'] * 11}, ensure_ascii=False),
            marker + json.dumps({'kind': 'note', 'content': 'x', 'tags': ['t' * 31]}, ensure_ascii=False),
            marker + json.dumps({'kind': 'note', 'content': 'x', 'tags': 'oops'}, ensure_ascii=False),
            marker + json.dumps({'kind': 'note', 'content': 'x', 'tags': [1]}, ensure_ascii=False),
            marker + json.dumps({'kind': 'note', 'content': 'x'}, ensure_ascii=False) + ' trailing',
        ]
        good = ['    ' + marker + json.dumps({'kind': 'note', 'content': f'条目 {i}'}, ensure_ascii=False)
                for i in range(7)]
        text, entries = strip_memory_markers('开头\n' + '\n'.join(bad + good) + '\n结尾')
        self.assertEqual([entry['content'] for entry in entries], [f'条目 {i}' for i in range(5)])
        self.assertEqual(text, '开头\n结尾')
        self.assertNotIn('FINEDU_MEMORY', text)

    def test_model_memories_are_stored_with_model_source_and_never_raise(self):
        with tempfile.TemporaryDirectory() as folder:
            store = Workspace(Path(folder), b'model-salt')
            record_model_memories(store, [
                {'kind': 'preference', 'content': '先给例子再总结', 'subject': '学习方法', 'tags': ['习惯'],
                 'evidence': '学生说希望先看例子'},
                {'kind': 'goal', 'content': '期末数学 90 分', 'subject': '', 'tags': [], 'evidence': ''}])
            listed = MemoryClient(MemoryMCPServer(store)).recall()
            self.assertEqual(listed['total'], 2)
            entries = {entry['kind']: entry for entry in listed['entries']}
            preference = entries['preference']
            self.assertEqual((preference['source'], preference['kindLabel'], preference['subject'],
                              preference['tags'], preference['evidence']),
                             ('模型记忆', '偏好', '学习方法', ['习惯'], '学生说希望先看例子'))
            self.assertEqual(entries['goal']['source'], '模型记忆')
            # Remembering the same content again merges and keeps the model source.
            record_model_memories(store, [{'kind': 'preference', 'content': '  先给例子再总结 ',
                                           'subject': '学习方法', 'tags': ['方法'], 'evidence': '补充'}])
            merged = [entry for entry in store.load_memories() if entry['kind'] == 'preference']
            self.assertEqual(len(merged), 1)
            self.assertEqual(merged[0]['source'], '模型记忆')
            self.assertEqual((merged[0]['tags'], merged[0]['evidence']), (['习惯', '方法'], '补充'))
            # Store failures are logged, never raised to the caller.
            with patch.object(store, 'insert_memory', side_effect=OSError('disk gone')):
                record_model_memories(store, [{'kind': 'note', 'content': '写不进去'}])
            with patch.object(store, 'load_memories', side_effect=OSError('disk gone')):
                record_model_memories(store, [{'kind': 'note', 'content': '读不出来'}])
            # The tool contract advertises the model source as a valid origin.
            self.assertIn('模型记忆', SOURCES)
            self.assertIn('模型记忆', TOOL_SOURCES)
            self.assertEqual(MemoryClient(MemoryMCPServer(store)).remember(
                'note', '来源校验', source='模型记忆')['entry']['source'], '模型记忆')


class MemoryApiTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        self.calls = []
        self.answers = []

        async def provider(request):
            if request.url.path == '/models':
                return httpx.Response(200, json={'data': [{
                    'id': 'mock', 'input_modalities': ['text'], 'output_modalities': ['text']}]})
            self.calls.append(json.loads(request.content))
            text = self.answers.pop(0) if self.answers else '好的'
            return httpx.Response(200, json={'choices': [{'finish_reason': 'stop',
                                                          'message': {'content': text, 'reasoning_content': 'x'}}]})

        api = create_app('test', Vault(self.root / 'test.dpapi'), httpx.MockTransport(provider),
                         AccountStore(self.root / 'account.sqlite3'))
        self.lifespan = api.router.lifespan_context(api)
        await self.lifespan.__aenter__()
        self.client = httpx.AsyncClient(base_url='http://test', transport=httpx.ASGITransport(app=api),
                                        headers={'X-FinEdu-Session': 'test'})

    async def asyncTearDown(self):
        await self.client.aclose()
        await self.lifespan.__aexit__(None, None, None)

    async def login(self, name):
        with patch.dict(os.environ, {SECRET_ENV: 'sk-unit-test-only'}):
            response = await self.client.post('/auth/login?username=' + name,
                                              content=dpapi(name.encode('utf-16-le'), decrypt=False))
        self.client.headers['X-FinEdu-Auth'] = response.json()['token']
        await self.client.get('/models')

    async def run_job(self, mode, *, prompt='问题', answer=None):
        if answer is not None:
            self.answers.append(answer)
        response = await self.client.post('/jobs', json=dict(mode=mode, prompt=prompt, model='mock', effort='none'))
        self.assertEqual(response.status_code, 202, response.text)
        path = '/jobs/' + response.json()['id']
        for _ in range(250):
            job = (await self.client.get(path)).json()
            if job['state'] == 'completed':
                return job
            self.assertNotEqual(job['state'], 'failed', job)
            await asyncio.sleep(.01)
        self.fail('Job timeout')

    async def test_manual_post_is_gone_and_model_memories_are_recorded(self):
        await self.login('student')
        # v2 removed the manual write endpoint; the route only supports GET and DELETE.
        manual = await self.client.post('/workspace/memories', json={'kind': 'note', 'content': 'x'})
        self.assertEqual(manual.status_code, 405)
        marker = 'FINEDU_MEMORY:'
        answer = ('先看例题，再一起总结。\n\n' + marker
                  + json.dumps({'kind': 'preference', 'content': '喜欢先看例题再总结', 'subject': '学习方法',
                                'tags': ['习惯'], 'evidence': '学生原话'}, ensure_ascii=False)
                  + '\n' + marker + json.dumps({'kind': 'weakness', 'content': '通分时容易漏乘'},
                                               ensure_ascii=False))
        job = await self.run_job('tutor', answer=answer)
        self.assertEqual(job['answer'], '先看例题，再一起总结。')
        self.assertNotIn('FINEDU_MEMORY', json.dumps(job, ensure_ascii=False))
        # The hidden memory policy is sent to tutor prompts and never surfaces in answers.
        self.assertIn('学习记忆规则', self.calls[-1]['messages'][0]['content'])
        listed = (await self.client.get('/workspace/memories')).json()
        self.assertEqual(listed['total'], 2)
        self.assertEqual(listed['byKind'], {'preference': 1, 'weakness': 1, 'goal': 0, 'note': 0})
        self.assertEqual(listed['byKindLabels'],
                         {'preference': '偏好', 'weakness': '薄弱点', 'goal': '目标', 'note': '笔记'})
        self.assertEqual(listed['bySubject'], {'学习方法': 1})
        by_kind = {entry['kind']: entry for entry in listed['entries']}
        preference = by_kind['preference']
        self.assertEqual((preference['source'], preference['kindLabel'], preference['subject'],
                          preference['tags'], preference['evidence']),
                         ('模型记忆', '偏好', '学习方法', ['习惯'], '学生原话'))
        self.assertEqual(by_kind['weakness']['source'], '模型记忆')
        # The next tutor prompt receives the recorded memories.
        await self.run_job('tutor')
        prompt = self.calls[-1]['messages'][-1]['content']
        self.assertIn('喜欢先看例题再总结', prompt)
        self.assertIn('通分时容易漏乘', prompt)
        # Delete works and unknown ids report 404 without leaking storage details.
        removed = await self.client.delete('/workspace/memories/' + preference['id'])
        self.assertEqual(removed.status_code, 200)
        self.assertEqual(removed.json()['message'], '已删除这条记忆。')
        missing = await self.client.delete('/workspace/memories/' + preference['id'])
        self.assertEqual((missing.status_code, missing.json()['detail']), (404, '未找到这条记忆，可能已删除。'))
        # Teachers cannot read or delete student memories; the manual route stays absent.
        await self.login('teacher')
        self.assertEqual((await self.client.get('/workspace/memories')).status_code, 403)
        self.assertEqual((await self.client.delete('/workspace/memories/mem_x')).status_code, 403)
        self.assertEqual((await self.client.post('/workspace/memories', json={'kind': 'note', 'content': 'x'})).status_code, 405)

    async def test_validation_hiding_cap_and_mode_rules(self):
        await self.login('student')
        marker = 'FINEDU_MEMORY:'
        # Invalid entries are dropped, and the key never comes back from a memory roundtrip.
        answer = ('正文\n' + marker + '{oops\n'
                  + marker + json.dumps({'kind': 'todo', 'content': 'x'}, ensure_ascii=False) + '\n'
                  + marker + json.dumps({'kind': 'note', 'content': '密钥 sk-unit-test-only 不能存',
                                         'subject': 'sk-unit-test-only', 'evidence': 'sk-unit-test-only',
                                         'tags': ['sk-unit-test-only']}, ensure_ascii=False) + '\n'
                  + marker + json.dumps({'kind': 'note', 'content': 'x' * 1001}, ensure_ascii=False) + '\n'
                  + marker + json.dumps({'kind': 'note', 'content': '正常条目 alpha'}, ensure_ascii=False))
        job = await self.run_job('tutor', answer=answer)
        self.assertEqual(job['answer'], '正文')
        listed = (await self.client.get('/workspace/memories')).json()
        self.assertEqual(listed['total'], 2)
        dumped = json.dumps(listed, ensure_ascii=False)
        self.assertNotIn('sk-unit-test-only', dumped)
        self.assertIn('[已隐藏]', dumped)
        self.assertIn('正常条目 alpha', dumped)
        # Only the first five valid entries of one answer are stored; the rest stay stripped.
        lines = [marker + json.dumps({'kind': 'note', 'content': f'批量 {i}'}, ensure_ascii=False) for i in range(7)]
        quiz = await self.run_job('quiz', answer='题目。\n' + '\n'.join(lines))
        self.assertEqual(quiz['answer'], '题目。')
        self.assertEqual((await self.client.get('/workspace/memories')).json()['total'], 7)
        # An answer without markers adds nothing.
        await self.run_job('quiz')
        self.assertEqual((await self.client.get('/workspace/memories')).json()['total'], 7)
        # review: the hidden policy is not sent and markers are stripped but never recorded;
        # the auto weakness for missed topics still works.
        reviewed = await self.run_job('review', answer='点评。\n'
                                      + marker + json.dumps({'kind': 'preference', 'content': '点评不该记录'},
                                                            ensure_ascii=False)
                                      + '\nFINEDU_GRADE:{"score":80,"topics":["几何"],"mistakes":["第 2 题：辅助线"]}')
        self.assertEqual(reviewed['answer'], '**本次成绩：80 / 100**\n\n点评。')
        self.assertNotIn('学习记忆规则', self.calls[-1]['messages'][0]['content'])
        self.assertNotIn('喜欢先看例题', self.calls[-1]['messages'][-1]['content'])
        listed = (await self.client.get('/workspace/memories')).json()
        self.assertEqual((listed['total'], listed['byKind']['weakness']), (8, 1))
        self.assertIn('几何', listed['bySubject'])
        self.assertNotIn('点评不该记录', json.dumps(listed['entries'], ensure_ascii=False))
        # lesson: the policy is not sent, markers are stripped, nothing is recorded.
        lesson = await self.run_job('lesson', answer='教案。\n'
                                    + marker + json.dumps({'kind': 'goal', 'content': '教案不该记录'},
                                                          ensure_ascii=False))
        self.assertEqual(lesson['answer'], '教案。')
        self.assertNotIn('学习记忆规则', self.calls[-1]['messages'][0]['content'])
        self.assertEqual((await self.client.get('/workspace/memories')).json()['total'], 8)

    async def test_memory_write_failure_never_breaks_the_job(self):
        await self.login('student')
        marker = 'FINEDU_MEMORY:'
        answer = '完整回答。\n' + marker + json.dumps({'kind': 'preference', 'content': '失败也不能影响答案'},
                                                      ensure_ascii=False)
        with patch('backend.agent.record_model_memories', side_effect=RuntimeError('boom')):
            job = await self.run_job('tutor', answer=answer)
        self.assertEqual(job['answer'], '完整回答。')
        self.assertEqual((await self.client.get('/workspace/memories')).json()['total'], 0)
        with patch('backend.workspace.Workspace.insert_memory', side_effect=OSError('disk gone')):
            job = await self.run_job('tutor', answer=answer)
        self.assertEqual(job['answer'], '完整回答。')
        self.assertEqual((await self.client.get('/workspace/memories')).json()['total'], 0)

    async def test_memory_read_failure_never_blocks_tutor_or_quiz(self):
        await self.login('student')
        marker = 'FINEDU_MEMORY:'
        answer = ('照常回答。\n' + marker
                  + json.dumps({'kind': 'note', 'content': '读取失败时模型记忆也不该写入'}, ensure_ascii=False))
        # A damaged memory blob must never turn ordinary tutor/quiz jobs into failures.
        with patch('backend.workspace.Workspace.load_memories', side_effect=OSError('disk gone')):
            job = await self.run_job('tutor', answer=answer)
        self.assertEqual(job['answer'], '照常回答。')
        self.assertEqual(len(self.calls), 1)
        self.assertNotIn('学习记忆：', self.calls[-1]['messages'][-1]['content'])
        self.assertIn('学习记忆规则', self.calls[-1]['messages'][0]['content'])
        with patch('backend.workspace.Workspace.load_memories', side_effect=OSError('disk gone')):
            quiz = await self.run_job('quiz', answer='题目。')
        self.assertEqual(quiz['answer'], '题目。')
        self.assertEqual(len(self.calls), 2)
        self.assertEqual((await self.client.get('/workspace/memories')).json()['total'], 0)

    async def test_storage_failure_maps_to_503(self):
        await self.login('student')
        with patch('backend.workspace.Workspace.load_memories', side_effect=OSError('disk gone')):
            listed = await self.client.get('/workspace/memories')
            self.assertEqual((listed.status_code, listed.json()['detail']),
                             (503, '无法读取学习记忆，请检查本地数据。'))
        # Deletion no longer reads the whole store first, so inject the failure at the delete itself.
        with patch('backend.workspace.Workspace.delete_memory', side_effect=OSError('disk gone')):
            removed = await self.client.delete('/workspace/memories/mem_x')
            self.assertEqual((removed.status_code, removed.json()['detail']),
                             (503, '学习记忆删除失败，请检查本地数据。'))
