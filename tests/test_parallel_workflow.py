import asyncio
import json
import unittest

import httpx

from backend.agent import AgentError, DELEGATION_MARKER, Generation, Scheduler, parse_delegation


class ParallelWorkflowTests(unittest.IsolatedAsyncioTestCase):
    """Synchronize with events, not elapsed time, to prove actual overlap and cancellation."""

    async def asyncSetUp(self):
        self.plans = {}
        self.prompts = {}
        self.started = {}
        self.release = {}
        self.stopped = set()
        self.fail = set()
        self.live = self.peak = 0
        client = httpx.AsyncClient(transport=httpx.MockTransport(self.provider))
        self.scheduler = Scheduler(client, timeout=10)
        self.addAsyncCleanup(client.aclose)
        self.addAsyncCleanup(self.scheduler.cancel_all)

    def submit(self, name, dependencies):
        plan = []
        for i, deps in enumerate(dependencies, 1):
            task = f'{name}-{i}'
            plan.append(dict(role='分析', task=task, dependsOn=deps))
            self.started[task] = asyncio.Event()
            self.release[task] = asyncio.Event()
        self.plans[name] = plan
        return self.scheduler.submit(b'sk-unit-test-only', 'tutor', name,
                                     Generation('mock', 'none', None), workflow=True)

    async def provider(self, request):
        messages = json.loads(request.content)['messages']
        system, prompt = messages[0]['content'], messages[-1]['content']
        if DELEGATION_MARKER in system:
            text = DELEGATION_MARKER + json.dumps(self.plans[prompt])
        elif '只读子代理' in system:
            task = json.loads(prompt.split('主对话委派（JSON）：')[1].splitlines()[0])['task']
            self.prompts[task] = prompt
            self.live += 1
            self.peak = max(self.live, self.peak)
            self.started[task].set()
            try:
                await self.release[task].wait()
                if task in self.fail:
                    return httpx.Response(429, text='private upstream error')
                text = f'结果<{task}>'
            finally:
                self.live -= 1
                self.stopped.add(task)
        else:
            self.prompts['summary'] = prompt
            text = '汇总完成'
        return httpx.Response(200, json={'choices': [{'message': {'content': text}}]})

    async def wait_for(self, *tasks):
        async with asyncio.timeout(3):
            await asyncio.gather(*(self.started[task].wait() for task in tasks))

    async def test_mixed_branches_run_as_soon_as_their_inputs_arrive(self):
        job = self.submit('a', [[], [], [2], [1, 3]])
        await self.wait_for('a-1', 'a-2')
        self.assertEqual(self.live, 2)
        self.assertEqual(job.view()['steps'][4]['dependsOn'], [1, 3])
        self.release['a-2'].set()
        await self.wait_for('a-3')
        self.assertEqual(self.live, 2)
        self.assertIn('结果<a-2>', self.prompts['a-3'])
        self.assertNotIn('a-4', self.prompts)
        self.release['a-3'].set()
        self.release['a-1'].set()
        await self.wait_for('a-4')
        self.assertIn('结果<a-1>', self.prompts['a-4'])
        self.assertIn('结果<a-3>', self.prompts['a-4'])
        self.assertNotIn('结果<a-2>', self.prompts['a-4'])
        self.assertNotIn('summary', self.prompts)
        self.release['a-4'].set()
        await asyncio.wait_for(job.task, 3)
        self.assertEqual(job.state, 'completed')
        positions = [self.prompts['summary'].index(f'结果<a-{i}>') for i in range(1, 5)]
        self.assertEqual(positions, sorted(positions))

    async def test_eight_parallel_and_shared_limit_across_conversations(self):
        first = self.submit('a', [[]] * 8)
        second = self.submit('b', [[], []])
        await self.wait_for(*(f'a-{i}' for i in range(1, 9)))
        self.assertEqual(self.live, 8)
        self.assertNotIn('b-1', self.prompts)
        await self.scheduler.cancel(first)
        await self.wait_for('b-1', 'b-2')
        self.assertEqual(self.peak, 8)
        self.assertEqual(len(self.stopped), 8)
        self.assertTrue(all(s.state == 'cancelled' for s in first.steps[1:]))
        await self.scheduler.cancel(second)
        self.assertEqual(self.live, 0)
        self.assertNotIn('summary', self.prompts)

    async def test_failure_cancels_siblings_and_skips_dependents(self):
        job = self.submit('a', [[], [], [1]])
        await self.wait_for('a-1', 'a-2')
        self.fail.add('a-1')
        self.release['a-1'].set()
        await asyncio.wait_for(job.task, 3)
        self.assertEqual(job.state, 'failed')
        self.assertIn('频繁', job.error)
        self.assertNotIn('private', str(job.view()))
        self.assertEqual([s.state for s in job.steps], ['completed', 'failed', 'cancelled', 'skipped', 'skipped'])
        self.assertEqual(self.stopped, {'a-1', 'a-2'})
        self.assertNotIn('a-3', self.prompts)
        self.assertNotIn('summary', self.prompts)

    def test_invalid_dependencies_rejected_before_execution(self):
        for deps in ([0], [-1], [2], [3], [True], ['1'], [1, 1], None, '1', [[]]):
            plan = [dict(role='甲', task='第一项'), dict(role='乙', task='第二项', dependsOn=deps)]
            with self.subTest(deps=deps), self.assertRaises(AgentError):
                parse_delegation(DELEGATION_MARKER + json.dumps(plan))
