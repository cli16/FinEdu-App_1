import asyncio
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import httpx

from backend.accounts import AccountStore
from backend.api import SECRET_ENV, create_app
from backend.vault import Vault, dpapi
from backend.workspace import Grade, Workspace, split_grade


class StudyTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        self.reports = []
        self.calls = []
        self.delay = asyncio.Event()
        self.delay.set()
        self.fail_report = False
        self.finish_reason = 'stop'
        self.result = '步骤需订正。\nFINEDU_GRADE:{"score":72.5,"topics":["代数"],"mistakes":["第一题：漏乘常数"]}'
        await self.start()

    async def start(self):
        api = create_app('test', Vault(self.root / 'test.dpapi'), httpx.MockTransport(self.provider),
                         AccountStore(self.root / 'account.sqlite3'))
        self.lifespan = api.router.lifespan_context(api)
        await self.lifespan.__aenter__()
        self.client = httpx.AsyncClient(base_url='http://test', transport=httpx.ASGITransport(app=api),
                                        headers={'X-FinEdu-Session': 'test'})
        await self.login('student')
        self.assertEqual((await self.client.get('/models')).status_code, 200)

    async def asyncTearDown(self):
        await self.client.aclose()
        await self.lifespan.__aexit__(None, None, None)

    async def login(self, name):
        with patch.dict(os.environ, {SECRET_ENV: 'sk-unit-test-only'}):
            response = await self.client.post('/auth/login?username=' + name,
                                              content=dpapi(name.encode('utf-16-le'), decrypt=False))
        self.client.headers['X-FinEdu-Auth'] = response.json()['token']

    async def provider(self, request):
        if request.url.path == '/models':
            return httpx.Response(200, json={'data': [{
                'id': 'mock', 'input_modalities': ['text'], 'output_modalities': ['text']}]})
        body = json.loads(request.content)
        messages = body['messages']
        if '五轮记录' in messages[0]['content']:
            batch = json.loads(messages[-1]['content'])
            self.reports.append(batch)
            await self.delay.wait()
            if self.fail_report:
                return httpx.Response(500)
            text = f"评价至第{batch[-1]['number']}轮"
        else:
            self.calls.append(messages)
            text = self.result
        return httpx.Response(200, json={'choices': [{'finish_reason': self.finish_reason,
                                                     'message': {'content': text, 'reasoning_content': '思考不保存'}}]})

    async def submit(self, mode='review'):
        r = await self.client.post('/jobs', json=dict(mode=mode, prompt='本次作答', model='mock', effort='none'))
        self.assertEqual(r.status_code, 202)
        path = '/jobs/' + r.json()['id']
        for _ in range(250):
            job = (await self.client.get(path)).json()
            if job['state'] == 'completed':
                return job
            self.assertNotEqual(job['state'], 'failed', job)
            await asyncio.sleep(.01)
        self.fail('Job timeout')

    async def snapshot(self, *, wait=False):
        for _ in range(250):
            data = (await self.client.get('/workspace')).json()
            if not wait or not data['generating']:
                return data
            await asyncio.sleep(.01)
        self.fail('Report timeout')

    async def test_keep_last_good_report_during_next_batch_and_after_failure(self):
        for _ in range(4):
            job = await self.submit()
            self.assertNotIn('FINEDU_GRADE', job['answer'])
        self.assertFalse(self.reports)
        await self.submit()
        self.assertEqual((await self.snapshot(wait=True))['report'], '评价至第5轮')
        for _ in range(4):
            await self.submit()
            self.assertEqual((await self.snapshot())['reportEnd'], 5)
        self.delay.clear()
        await self.submit()
        pending = await self.snapshot()
        self.assertEqual((pending['total'], pending['report'], pending['generating']), (10, '评价至第5轮', True))
        self.delay.set()
        self.assertEqual((await self.snapshot(wait=True))['report'], '评价至第10轮')
        self.fail_report = True
        await asyncio.gather(*(self.submit() for _ in range(5)))
        data = await self.snapshot(wait=True)
        self.assertEqual((data['total'], data['reportEnd'], data['report']), (15, 10, '评价至第10轮'))
        self.assertEqual([[row['number'] for row in b] for b in self.reports],
                         [list(range(i, i + 5)) for i in (1, 6, 11)])
        self.assertNotIn('feedback', self.reports[0][0])
        self.assertEqual(len(data['rounds']), 10)
        self.assertEqual(len((await self.client.get('/workspace?end=5')).json()['rounds']), 5)
        await self.asyncTearDown()
        await self.start()
        self.assertEqual((await self.snapshot())['report'], '评价至第10轮')
        self.assertEqual(len(self.reports), 3)

    async def test_memory_and_student_only_access(self):
        memory = '每天复习分配律'
        self.result = '好的\nFINEDU_MEMORY:' + json.dumps(
            {'kind': 'preference', 'content': memory, 'subject': '学习方法'}, ensure_ascii=False)
        job = await self.submit('tutor')
        self.assertEqual(job['answer'], '好的')
        self.assertNotIn('FINEDU_MEMORY', job['answer'])
        self.assertNotIn(memory, self.calls[-1][-1]['content'])
        listed = (await self.client.get('/workspace/memories')).json()
        self.assertEqual((listed['total'], listed['entries'][0]['source']), (1, '模型记忆'))
        # Review does not inject memory; its auto weakness is recorded too.
        self.result = '步骤需订正。\nFINEDU_GRADE:{"score":72.5,"topics":["代数"],"mistakes":["第一题：漏乘常数"]}'
        reviewed = await self.submit()
        self.assertNotIn(memory, self.calls[-1][-1]['content'])
        self.assertIn('FINEDU_GRADE', self.calls[-1][0]['content'])
        self.assertEqual((await self.snapshot())['total'], 1)
        data = await self.snapshot()
        self.assertEqual(data['rounds'][0]['mistakes'], ['第一题：漏乘常数'])
        self.assertNotIn('思考不保存', str(data))
        for mode in ('tutor', 'quiz'):
            await self.submit(mode)
            self.assertIn(memory, self.calls[-1][-1]['content'])
            self.assertIn('代数', self.calls[-1][-1]['content'])
        # The review round automatically records a weakness for each missed topic.
        listed = (await self.client.get('/workspace/memories')).json()
        self.assertEqual(listed['total'], 2)
        self.assertEqual(listed['byKind']['weakness'], 1)
        self.assertIn('代数', listed['bySubject'])
        self.assertEqual((await self.snapshot())['total'], 1)
        await self.login('teacher')
        self.assertEqual((await self.client.get('/workspace')).status_code, 403)
        self.assertEqual((await self.client.get('/workspace/memories')).status_code, 403)
        self.assertEqual((await self.client.post('/workspace/memories', json={'kind': 'note', 'content': 'x'})).status_code, 405)
        self.assertEqual((await self.client.delete('/workspace/memories/' + listed['entries'][0]['id'])).status_code, 403)
        self.assertEqual((await self.client.get('/jobs/' + job['id'])).status_code, 404)
        self.result = '请提供作答。'
        await self.submit()
        self.assertNotIn('FINEDU_GRADE', self.calls[-1][0]['content'])
        await self.login('student')
        self.assertEqual((await self.snapshot())['total'], 1)
        self.assertNotIn(memory.encode(), next(self.root.rglob('learning.sqlite3')).read_bytes())

    async def test_ungraded_does_not_advance_count(self):
        self.finish_reason = 'length'
        self.assertIn('未记录成绩', (await self.submit())['answer'])
        self.finish_reason = 'stop'
        self.result = '请提供作答。'
        self.assertIn('未记录成绩', (await self.submit())['answer'])
        self.result = '点评\nFINEDU_GRADE:{"score":110,"topics":["数学"],"mistakes":[]}'
        await self.submit()
        self.assertEqual((await self.snapshot())['total'], 0)

    async def test_shutdown_during_report_keeps_saved_grade_and_prior_report(self):
        for _ in range(5):
            await self.submit()
        self.assertEqual((await self.snapshot(wait=True))['reportEnd'], 5)
        self.delay.clear()
        for _ in range(5):
            await self.submit()
        self.assertTrue((await self.snapshot())['generating'])
        await self.asyncTearDown()
        self.delay.set()
        await self.start()
        data = await self.snapshot()
        self.assertEqual((data['total'], data['reportEnd'], data['generating']), (10, 5, False))
        self.assertEqual(len(self.reports), 2)


class StoreTests(unittest.TestCase):
    def test_idempotence_and_out_of_order_results(self):
        with tempfile.TemporaryDirectory() as folder:
            store = Workspace(Path(folder), b'test')
            row = Grade(score=0, topics=['运算'], mistakes=['符号错误'])
            self.assertEqual(store.append('same', row, '反馈'), 1)
            self.assertIsNone(store.append('same', row, '反馈'))
            store.publish(10, '新评价')
            store.publish(5, '旧评价')
            self.assertEqual(store.snapshot()['report'], '新评价')
            self.assertEqual(store.snapshot()['total'], 1)

    def test_strict_metadata(self):
        for score in (False, '85', -1, 101, None, float('nan')):
            body = '点评\nFINEDU_GRADE:' + json.dumps(dict(score=score, topics=['运算'], mistakes=[]))
            self.assertIsNone(split_grade(body, 'fake')[1])
        self.assertEqual(split_grade('正确\nFINEDU_GRADE:{"score":100,"topics":["运算"],"mistakes":[]}', 'fake')[1].score, 100)
