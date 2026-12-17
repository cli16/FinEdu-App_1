import asyncio
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import httpx

from backend.accounts import AccountStore
from backend.agent import Job
from backend.api import SECRET_ENV, create_app
from backend.suggestion import (MAX_SUGGESTION_CHARS, SENSITIVE_WORDS, SUGGESTION_MARKER,
                                SUGGESTION_POLICY, strip_suggestion)
from backend.vault import Vault, dpapi

REQUIRED_SENSITIVE_WORDS = ('授权', '审批', '批准', '同意', '确认发送', '删除全部', '清空全部',
                            '密码', '密钥', '令牌')


def marker(text):
    return SUGGESTION_MARKER + json.dumps({'text': text}, ensure_ascii=False)


class SuggestionParserTests(unittest.TestCase):
    def test_plain_answer_is_returned_byte_identical(self):
        for plain in ('普通回答', '  保留首尾空白  ', '段落一\n\n\n段落二\n',
                      '正文提到 FINEDU_SUGGESTION:{"text":"不是行首"} 但不在行首', ''):
            with self.subTest(plain=plain):
                self.assertEqual(strip_suggestion(plain), (plain, None))

    def test_valid_marker_is_extracted_and_removed(self):
        answer = '先看例题。\n\n' + marker(' 请再给我讲一下分配律的易错点 ') + '\n'
        self.assertEqual(strip_suggestion(answer), ('先看例题。', '请再给我讲一下分配律的易错点'))
        indented = '正文。\n  \t' + marker('请再出一道同类题') + '  \r\n结尾。'
        self.assertEqual(strip_suggestion(indented), ('正文。\n结尾。', '请再出一道同类题'))

    def test_length_boundary_and_whitespace_trim(self):
        exact = '题' * MAX_SUGGESTION_CHARS
        text, suggestion = strip_suggestion('正文\n' + marker('  ' + exact + '  '))
        self.assertEqual((text, suggestion), ('正文', exact))
        self.assertIsNone(strip_suggestion('正文\n' + marker('题' * (MAX_SUGGESTION_CHARS + 1)))[1])
        self.assertIsNone(strip_suggestion('正文\n' + marker('   '))[1])

    def test_invalid_payloads_are_removed_and_discarded(self):
        bad_payloads = [
            'not-json',
            '[]',
            json.dumps(['text']),
            json.dumps({}),
            json.dumps({'text': 42}),
            json.dumps({'text': ['x']}),
            json.dumps({'text': '好' * (MAX_SUGGESTION_CHARS + 1)}, ensure_ascii=False),
            json.dumps({'text': '   '}, ensure_ascii=False),
            json.dumps({'text': '请**重点**讲解分配律'}, ensure_ascii=False),
            json.dumps({'text': '请用\x60代码\x60演示'}, ensure_ascii=False),
            json.dumps({'text': '请看#标题'}, ensure_ascii=False),
            json.dumps({'text': '请讲解 a_b 的含义'}, ensure_ascii=False),
            json.dumps({'text': '[链接] 的用法'}, ensure_ascii=False),
            json.dumps({'text': '{集合} 的表示'}, ensure_ascii=False),
            json.dumps({'text': '<标签> 的写法'}, ensure_ascii=False),
            json.dumps({'text': '请讲解垂直符号 a|b'}, ensure_ascii=False),
            json.dumps({'text': '请讲讲 ~ 的含义'}, ensure_ascii=False),
            json.dumps({'text': '第一行\n第二行'}, ensure_ascii=False),
            json.dumps({'text': '带控制\x07字符'}, ensure_ascii=False),
            json.dumps({'text': '把 FINEDU_SUGGESTION 写进正文'}, ensure_ascii=False),
            json.dumps({'text': '再讲一遍洛必达法则', 'extra': 1}, ensure_ascii=False),
            *[json.dumps({'text': '请帮我处理' + word + '相关的事情'}, ensure_ascii=False)
              for word in REQUIRED_SENSITIVE_WORDS],
        ]
        for payload in bad_payloads:
            with self.subTest(payload=payload):
                answer = '正文。\n' + SUGGESTION_MARKER + payload + '\n结尾。'
                text, suggestion = strip_suggestion(answer)
                self.assertEqual(text, '正文。\n结尾。')
                self.assertIsNone(suggestion)
                self.assertNotIn(SUGGESTION_MARKER, text)

    def test_multiple_markers_keep_first_valid_and_remove_all(self):
        answer = ('开头。\n\n'
                  + SUGGESTION_MARKER + '{bad\n'
                  + marker('请给我出一道类似的练习题') + '\n'
                  + marker('再讲讲这道题的另一种解法') + '\n'
                  + '结尾。\n')
        text, suggestion = strip_suggestion(answer)
        self.assertEqual(text, '开头。\n\n结尾。')
        self.assertEqual(suggestion, '请给我出一道类似的练习题')
        self.assertNotIn('FINEDU_SUGGESTION', text)

    def test_marker_anywhere_and_inline_mentions_are_preserved(self):
        inline = '普通句子提到 FINEDU_SUGGESTION:{"text":"保留"} 但不在行首。'
        answer = (marker('首行建议') + '\n' + inline + '\n中间正文\n'
                  + '  ' + marker('中间建议') + '  \n结束。')
        text, suggestion = strip_suggestion(answer)
        self.assertEqual(text, inline + '\n中间正文\n结束。')
        self.assertEqual(suggestion, '首行建议')

    def test_blank_lines_collapse_only_after_marker_removal(self):
        answer = '第一段。\n\n' + SUGGESTION_MARKER + '{}\n\n\n\n第二段。\n'
        self.assertEqual(strip_suggestion(answer), ('第一段。\n\n第二段。', None))
        plain = '第一段。\n\n\n\n第二段。\n'
        self.assertEqual(strip_suggestion(plain), (plain, None))

    def test_never_raises_on_internal_errors(self):
        answer = '正文。\n' + marker('正常建议') + '\n结尾。'
        with mock.patch('backend.suggestion.json.loads', side_effect=TypeError('boom')):
            text, suggestion = strip_suggestion(answer)
        self.assertEqual(text, '正文。\n结尾。')
        self.assertIsNone(suggestion)
        self.assertEqual(strip_suggestion(None), (None, None))

    def test_policy_covers_required_rules(self):
        for phrase in ('下一步最可能发送', '不是助手下一步', '最末尾另起一行',
                       'FINEDU_SUGGESTION:{"text":"…"}', '15–60', '纯文本',
                       '教师', '学生', '最近几轮对话', '最新一条已完成回复',
                       '任务完成情况', '知识点', 'lesson', 'quiz', 'review',
                       '独立成立', '上一轮', '刚才', 'tutor', 'coach',
                       '授权', '审批', '确认发送', '写入档案', '删除数据',
                       '没有合适建议时完全不输出'):
            self.assertIn(phrase, SUGGESTION_POLICY)

    def test_job_view_exposes_suggestion_only_when_completed(self):
        self.assertIsNone(Job().view()['suggestion'])
        completed = Job(state='completed', answer='回答', suggestion='请再给我一道练习题').view()
        self.assertEqual(completed['suggestion'], '请再给我一道练习题')
        for state in ('queued', 'running', 'failed', 'cancelled'):
            with self.subTest(state=state):
                self.assertIsNone(Job(state=state, suggestion='不应出现').view()['suggestion'])
        for word in REQUIRED_SENSITIVE_WORDS:
            self.assertIn(word, SENSITIVE_WORDS)


class SuggestionApiTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.folder = tempfile.TemporaryDirectory()
        self.addCleanup(self.folder.cleanup)
        self.root = Path(self.folder.name)
        self.calls = []
        self.answers = []
        self.chat_requests = 0
        self.code = 200

        async def provider(request):
            if request.url.path == '/models':
                return httpx.Response(200, json={'data': [{
                    'id': 'mock', 'input_modalities': ['text'], 'output_modalities': ['text']}]})
            self.chat_requests += 1
            body = json.loads(request.content)
            self.calls.append(body)
            if self.code != 200:
                return httpx.Response(self.code, json={'error': {'message': 'private'}})
            system = body['messages'][0]['content']
            if '五轮记录' in system:
                text = ('阶段评价报告\n'
                        + marker('进度报告不该采用建议') + '\n'
                        + 'FINEDU_STUDY: {"op":"profile","markdown":"不能写"}')
            else:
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
        with mock.patch.dict(os.environ, {SECRET_ENV: 'sk-unit-test-only'}):
            response = await self.client.post('/auth/login?username=' + name,
                                              content=dpapi(name.encode('utf-16-le'), decrypt=False))
        self.assertEqual(response.status_code, 200, response.text)
        self.client.headers['X-FinEdu-Auth'] = response.json()['token']
        self.assertEqual((await self.client.get('/models')).status_code, 200)

    async def submit(self, mode, *, prompt='问题', history=None, workflow=False):
        payload = dict(mode=mode, prompt=prompt, model='mock', effort='none',
                       confirmSend=mode == 'coach')
        if history is not None:
            payload['history'] = history
        if workflow:
            payload['workflow'] = True
        response = await self.client.post('/jobs', json=payload)
        self.assertEqual(response.status_code, 202, response.text)
        return response.json()

    async def run_job(self, mode, *, prompt='问题', answer=None, history=None, workflow=False):
        if answer is not None:
            self.answers.append(answer)
        submitted = await self.submit(mode, prompt=prompt, history=history, workflow=workflow)
        self.assertIsNone(submitted['suggestion'])
        path = '/jobs/' + submitted['id']
        for _ in range(500):
            job = (await self.client.get(path)).json()
            if job['state'] == 'completed':
                return job
            self.assertNotEqual(job['state'], 'failed', job)
            self.assertNotEqual(job['state'], 'cancelled', job)
            await asyncio.sleep(.005)
        self.fail('Job timeout')

    async def wait_report(self):
        for _ in range(500):
            snapshot = (await self.client.get('/workspace')).json()
            if snapshot['report']:
                return snapshot
            await asyncio.sleep(.01)
        self.fail('Report timeout')

    async def test_suggestion_extracted_from_answer(self):
        await self.login('student')
        answer = '先看例题，再总结。\n\n' + marker('请再给我一道同类练习题')
        job = await self.run_job('tutor', answer=answer)
        self.assertEqual(job['state'], 'completed')
        self.assertEqual(job['answer'], '先看例题，再总结。')
        self.assertEqual(job['suggestion'], '请再给我一道同类练习题')
        self.assertNotIn('FINEDU_SUGGESTION', json.dumps(job, ensure_ascii=False))

    async def test_no_marker_keeps_answer_byte_identical(self):
        await self.login('student')
        answer = '  普通回答\n\n保留空白  '
        job = await self.run_job('quiz', answer=answer)
        self.assertEqual(job['answer'], answer)
        self.assertIsNone(job['suggestion'])

    async def test_invalid_payloads_keep_job_completed(self):
        await self.login('student')
        payloads = [
            'not-json',
            json.dumps({}),
            json.dumps({'text': 42}),
            json.dumps({'text': '好' * (MAX_SUGGESTION_CHARS + 1)}, ensure_ascii=False),
            json.dumps({'text': '请**重点**讲解'}, ensure_ascii=False),
            json.dumps({'text': '第一行\n第二行'}, ensure_ascii=False),
            json.dumps({'text': '带\x07控制字符'}, ensure_ascii=False),
            json.dumps({'text': '请帮我处理授权相关的事情'}, ensure_ascii=False),
        ]
        for payload in payloads:
            with self.subTest(payload=payload):
                answer = '回答正文。\nFINEDU_SUGGESTION:' + payload + '\n结尾。'
                job = await self.run_job('quiz', answer=answer)
                self.assertEqual(job['state'], 'completed')
                self.assertEqual(job['answer'], '回答正文。\n结尾。')
                self.assertIsNone(job['suggestion'])
                self.assertNotIn('FINEDU_SUGGESTION', job['answer'])

    async def test_multiple_markers_use_first_valid_and_remove_all(self):
        await self.login('student')
        answer = ('开头。\n\nFINEDU_SUGGESTION:{bad\n'
                  + marker('请再给我两道分配律练习题') + '\n'
                  + marker('换一种更简单的方法讲一遍') + '\n结尾。')
        job = await self.run_job('quiz', answer=answer)
        self.assertEqual(job['answer'], '开头。\n\n结尾。')
        self.assertEqual(job['suggestion'], '请再给我两道分配律练习题')
        self.assertNotIn('FINEDU_SUGGESTION', json.dumps(job, ensure_ascii=False))

    async def test_marker_at_start_middle_and_inline_sentence_preserved(self):
        await self.login('student')
        inline = '普通句子提到 FINEDU_SUGGESTION:{"text":"保留"} 但不是行首标记。'
        answer = (marker('首行建议') + '\n' + inline + '\n中间正文\n'
                  + '  ' + marker('中间建议') + '  \n结束。')
        job = await self.run_job('quiz', answer=answer)
        self.assertEqual(job['answer'], inline + '\n中间正文\n结束。')
        self.assertEqual(job['suggestion'], '首行建议')

    async def test_review_suggestion_is_stripped_before_grade_parsing(self):
        await self.login('student')
        answer = ('点评正文。\n'
                  + marker('请针对第 2 题再讲一遍') + '\n'
                  + 'FINEDU_GRADE:{"score":80,"topics":["几何"],"mistakes":[]}')
        job = await self.run_job('review', answer=answer)
        self.assertEqual(job['answer'], '**本次成绩：80 / 100**\n\n点评正文。')
        self.assertEqual(job['suggestion'], '请针对第 2 题再讲一遍')
        self.assertEqual((await self.client.get('/workspace')).json()['total'], 1)

    async def test_single_shot_no_history_suggestion_is_independent(self):
        await self.login('student')
        answer = '练习建议。\n' + marker('请再给我出一道一元一次方程练习题')
        job = await self.run_job('lesson', prompt='出几道一元一次方程题', answer=answer)
        self.assertEqual(job['suggestion'], '请再给我出一道一元一次方程练习题')
        for word in ('上一轮', '刚才'):
            self.assertNotIn(word, job['suggestion'])
        body = self.calls[-1]
        system = body['messages'][0]['content']
        self.assertIn(SUGGESTION_POLICY, system)
        self.assertTrue(system.endswith(SUGGESTION_POLICY))
        self.assertEqual(len(body['messages']), 2)
        self.assertIn('单次任务', SUGGESTION_POLICY)
        self.assertIn('独立成立', SUGGESTION_POLICY)

    async def test_all_main_modes_include_policy(self):
        await self.login('student')
        cases = [
            ('tutor', '答疑。\n' + marker('请再举一个生活中的例子'), '请再举一个生活中的例子'),
            ('coach', '教练回答。\n' + marker('请帮我安排明天的学习计划'), '请帮我安排明天的学习计划'),
            ('lesson', '教案。\n' + marker('请把课堂导入部分再细化一下'), '请把课堂导入部分再细化一下'),
            ('quiz', '题目。\n' + marker('请再出一道难度更高的题'), '请再出一道难度更高的题'),
            ('review', '点评。\nFINEDU_GRADE:{"score":80,"topics":["几何"],"mistakes":[]}\n'
                       + marker('请针对第 2 题再讲一遍'), '请针对第 2 题再讲一遍'),
        ]
        for mode, answer, expected in cases:
            with self.subTest(mode=mode):
                job = await self.run_job(mode, answer=answer)
                self.assertEqual(job['state'], 'completed')
                self.assertEqual(job['suggestion'], expected)
                system = self.calls[-1]['messages'][0]['content']
                self.assertIn(SUGGESTION_POLICY, system)
                self.assertTrue(system.endswith(SUGGESTION_POLICY))

    async def test_specialist_and_progress_exclude_policy_and_strip_markers(self):
        await self.login('student')
        self.answers.extend([
            'FINEDU_DELEGATE: [{"role":"核对","task":"检查解题步骤"}]',
            '子代理结论\n' + marker('子代理不该采用的建议'),
            '汇总回答\n' + marker('请再检查一下第二步计算'),
        ])
        job = await self.run_job('tutor', workflow=True)
        self.assertEqual(job['answer'], '汇总回答')
        self.assertEqual(job['suggestion'], '请再检查一下第二步计算')
        self.assertEqual(job['steps'][1]['result'], '子代理结论')
        dumped = json.dumps(job, ensure_ascii=False)
        self.assertNotIn('子代理不该采用的建议', dumped)
        self.assertNotIn('FINEDU_SUGGESTION', dumped)
        specialist = [call for call in self.calls
                      if '只读子代理' in call['messages'][0]['content']]
        self.assertEqual(len(specialist), 1)
        self.assertNotIn(SUGGESTION_POLICY, specialist[0]['messages'][0]['content'])
        main_calls = [call for call in self.calls
                      if '只读子代理' not in call['messages'][0]['content']]
        self.assertEqual(len(main_calls), 2)
        for call in main_calls:
            self.assertIn(SUGGESTION_POLICY, call['messages'][0]['content'])
        for _ in range(5):
            grade = '点评。\nFINEDU_GRADE:{"score":80,"topics":["分配律"],"mistakes":[]}'
            await self.run_job('review', answer=grade)
        snapshot = await self.wait_report()
        self.assertEqual(snapshot['report'], '阶段评价报告')
        self.assertNotIn('FINEDU_SUGGESTION', json.dumps(snapshot, ensure_ascii=False))
        progress = [call for call in self.calls if '五轮记录' in call['messages'][0]['content']]
        self.assertEqual(len(progress), 1)
        self.assertNotIn(SUGGESTION_POLICY, progress[0]['messages'][0]['content'])
        self.assertNotIn('智能输入建议规则', progress[0]['messages'][0]['content'])

    async def test_suggestions_do_not_trigger_memory_archive_or_draft_writes(self):
        await self.login('student')
        tutor = await self.run_job('tutor', answer='答疑。\n' + marker('请把刚才的公式再推导一遍'))
        self.assertEqual(tutor['suggestion'], '请把刚才的公式再推导一遍')
        self.assertEqual((await self.client.get('/workspace/memories')).json()['total'], 0)
        archive = (await self.client.get('/study/archive')).json()
        self.assertEqual((archive['profile'], archive['plan']), ('', ''))
        quiz = await self.run_job('quiz', answer='题目。\n' + marker('请公布这几道题的参考答案'))
        self.assertEqual(quiz['suggestion'], '请公布这几道题的参考答案')
        self.assertEqual((await self.client.get('/workspace/memories')).json()['total'], 0)
        archive = (await self.client.get('/study/archive')).json()
        self.assertEqual((archive['profile'], archive['plan']), ('', ''))
        coach = await self.run_job('coach', answer='教练回复。\n' + marker('请帮我制定明天的学习安排'))
        self.assertEqual(coach['answer'], '教练回复。')
        self.assertEqual(coach['suggestion'], '请帮我制定明天的学习安排')
        self.assertNotIn('drafts', coach)
        archive = (await self.client.get('/study/archive')).json()
        self.assertEqual((archive['profile'], archive['plan']), ('', ''))
        self.assertNotIn('请帮我制定明天的学习安排', json.dumps(archive, ensure_ascii=False))
        combined = await self.run_job('coach', answer=(
            '拟更新画像。\n' + marker('请帮我制定明天的学习安排') + '\n'
            'FINEDU_STUDY: ' + json.dumps({'op': 'profile', 'markdown': '# 画像\n目标：期末 90 分'},
                                          ensure_ascii=False)))
        self.assertEqual(combined['answer'], '拟更新画像。')
        self.assertEqual(combined['suggestion'], '请帮我制定明天的学习安排')
        self.assertEqual(combined['drafts'][0]['kind'], 'profile')
        self.assertNotIn('请帮我制定明天的学习安排',
                         json.dumps(combined['drafts'], ensure_ascii=False))
        approved = await self.client.post(f"/jobs/{combined['id']}/archive/approve")
        self.assertEqual(approved.status_code, 200)
        archive = (await self.client.get('/study/archive')).json()
        self.assertEqual(archive['profile'], '# 画像\n目标：期末 90 分\n')
        self.assertNotIn('请帮我制定明天的学习安排', json.dumps(archive, ensure_ascii=False))
        self.assertEqual((await self.client.get('/workspace/memories')).json()['total'], 0)

    async def test_one_tutor_job_uses_exactly_one_provider_call(self):
        await self.login('student')
        self.assertEqual(self.chat_requests, 0)
        job = await self.run_job('tutor', answer='回答。\n' + marker('请再给我一道练习题'))
        self.assertEqual(job['suggestion'], '请再给我一道练习题')
        self.assertEqual(self.chat_requests, 1)
        self.assertEqual(len(self.calls), 1)
        body = self.calls[0]
        self.assertEqual(body['model'], 'mock')
        self.assertEqual(body['thinking'], {'type': 'disabled'})
        self.assertNotIn('max_tokens', body)
        self.assertIn(SUGGESTION_POLICY, body['messages'][0]['content'])

    async def test_strip_suggestion_failure_never_breaks_the_job(self):
        await self.login('student')
        with mock.patch('backend.agent.strip_suggestion', side_effect=RuntimeError('boom')):
            job = await self.run_job('tutor', answer='正常回答。\n' + marker('不应影响任务'))
            plain = await self.run_job('quiz', answer='普通回答')
        self.assertEqual(job['state'], 'completed')
        self.assertEqual(job['answer'], '正常回答。')
        self.assertIsNone(job['suggestion'])
        self.assertNotIn('FINEDU_SUGGESTION', job['answer'])
        self.assertEqual(plain['state'], 'completed')
        self.assertEqual(plain['answer'], '普通回答')
        self.assertIsNone(plain['suggestion'])

    async def test_failed_job_has_no_suggestion(self):
        await self.login('student')
        self.code = 401
        submitted = await self.submit('tutor')
        self.assertIsNone(submitted['suggestion'])
        path = '/jobs/' + submitted['id']
        for _ in range(500):
            job = (await self.client.get(path)).json()
            if job['state'] in ('completed', 'failed', 'cancelled'):
                break
            await asyncio.sleep(.005)
        self.assertEqual(job['state'], 'failed')
        self.assertIsNone(job['suggestion'])
