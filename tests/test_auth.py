"""Two demo accounts (teacher, student): hashed passwords, backend tokens, gated endpoints."""
import json
import tempfile
import threading
import unittest
from pathlib import Path

import httpx

from backend.accounts import AccountStore
from backend.api import create_app
from backend.vault import dpapi

SESSION = {'X-FinEdu-Session': 'test-session'}
ACCOUNTS = ('teacher', 'student')
WRONG = 'not-the-password'
RULE = '密码长度需为 1–128 位，且不含控制字符。'
UNAVAILABLE = '账户数据不可用，请检查本地账户文件。'


class EmptyVault:
    def load(self, entropy):
        return None

    def replace(self, key, entropy):
        pass


def envelope(value: bytes) -> bytes:
    return dpapi(value, decrypt=False)


def secret(text: str) -> bytes:
    return envelope(text.encode('utf-16-le'))


class AuthTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.folder = tempfile.TemporaryDirectory()
        self.addCleanup(self.folder.cleanup)
        self.path = Path(self.folder.name) / 'account.json'
        await self.start()

    async def start(self):
        api = create_app('test-session', EmptyVault(), httpx.MockTransport(None),
                         AccountStore(self.path))
        await self.enterAsyncContext(api.router.lifespan_context(api))
        self.client = await self.enterAsyncContext(httpx.AsyncClient(
            base_url='http://test', transport=httpx.ASGITransport(app=api), headers=SESSION))

    async def login(self, username='teacher', password=None):
        r = await self.client.post(f'/auth/login?username={username}',
                                   content=secret(password if password is not None else username))
        self.assertEqual(r.status_code, 200, r.text)
        return r.json()['token']

    def use(self, token):
        self.client.headers['X-FinEdu-Auth'] = token

    async def test_two_demo_accounts_are_created_with_username_passwords(self):
        state = (await self.client.get('/auth/state')).json()
        self.assertEqual(state, {'initialized': True, 'authenticated': False, 'loadError': False,
                                 'accounts': list(ACCOUNTS)})
        raw = self.path.read_bytes()
        self.assertNotIn('teacher'.encode('utf-16-le'), raw)
        self.assertNotIn('student'.encode('utf-16-le'), raw)
        data = json.loads(raw)
        self.assertEqual(data['version'], 2)
        self.assertEqual([item['username'] for item in data['accounts']], list(ACCOUNTS))
        for item in data['accounts']:
            self.assertEqual(item['algorithm'], 'pbkdf2_sha256')
            self.assertGreaterEqual(item['iterations'], 100_000)
            self.assertNotIn('password', item)
            self.assertEqual(len(item['salt']), 24)
            self.assertEqual(len(item['hash']), 44)
        teacher = await self.login('teacher')
        student = await self.login('student')
        self.assertEqual((await self.client.get('/auth/state', headers={'X-FinEdu-Auth': teacher})).json()['authenticated'], True)
        self.use(teacher)
        self.assertEqual((await self.client.get('/status')).status_code, 200)
        self.use(student)
        self.assertEqual((await self.client.get('/status')).status_code, 200)

    async def test_login_checks_account_and_password(self):
        wrong = await self.client.post('/auth/login?username=teacher', content=secret(WRONG))
        self.assertEqual((wrong.status_code, wrong.json()['detail']), (401, '账号或密码不正确。'))
        self.assertNotIn(WRONG.encode(), wrong.content)
        other = await self.client.post('/auth/login?username=teacher', content=secret('student'))
        self.assertEqual((other.status_code, other.json()['detail']), (401, '账号或密码不正确。'))
        unknown = await self.client.post('/auth/login?username=admin', content=secret('teacher'))
        self.assertEqual((unknown.status_code, unknown.json()['detail']), (401, '账号或密码不正确。'))
        self.assertEqual((await self.client.post('/auth/login', content=secret('teacher'))).status_code, 401)
        right = await self.client.post('/auth/login?username=teacher', content=secret('teacher'))
        self.assertEqual(right.status_code, 200)
        self.assertEqual(right.json()['username'], 'teacher')
        self.assertNotIn('password', right.json())
        self.use(right.json()['token'])
        self.assertEqual((await self.client.get('/status')).status_code, 200)

    async def test_protected_endpoints_need_the_token(self):
        for method, path in [('GET', '/status'), ('GET', '/models'), ('GET', '/jobs/none'),
                             ('POST', '/jobs'), ('DELETE', '/auth/logout')]:
            body = b'' if method in ('POST', 'PUT') else None
            r = await self.client.request(method, path, content=body)
            self.assertEqual((r.status_code, r.json()['detail']), (401, '请先登录。'), path)
        self.assertEqual((await self.client.get('/auth/state')).status_code, 200)

    async def test_logout_drops_only_the_current_token(self):
        self.use(await self.login('teacher'))
        student = await self.login('student')
        self.assertEqual((await self.client.delete('/auth/logout')).json(), {'authenticated': False})
        self.assertEqual((await self.client.get('/status')).status_code, 401)
        self.use(student)
        self.assertEqual((await self.client.get('/status')).status_code, 200)

    async def test_password_policy_is_enforced_before_verification(self):
        before = self.path.read_bytes()
        for bad in [secret(''), secret('x' * 129), secret('pass\tword12'),
                    envelope(b'\x00'), envelope(b'\x00\xd8' + b'a' * 20)]:
            r = await self.client.post('/auth/login?username=teacher', content=bad)
            self.assertEqual((r.status_code, r.json()['detail']), (400, RULE))
        r = await self.client.post('/auth/login?username=teacher', content=b'not-a-dpapi-blob')
        self.assertEqual((r.status_code, r.json()['detail']), (400, '密码解密失败，请重新输入。'))
        self.assertEqual(self.path.read_bytes(), before)
        self.assertEqual((await self.client.post('/auth/login?username=teacher',
                                                  content=secret('teacher'))).status_code, 200)

    async def test_repeated_failures_lock_only_that_account(self):
        for _ in range(5):
            r = await self.client.post('/auth/login?username=teacher', content=secret(WRONG))
            self.assertEqual(r.status_code, 401)
        r = await self.client.post('/auth/login?username=teacher', content=secret('teacher'))
        self.assertEqual((r.status_code, r.json()['detail']), (429, '登录尝试过多，请稍后再试。'))
        student = await self.client.post('/auth/login?username=student', content=secret('student'))
        self.assertEqual(student.status_code, 200)

    async def test_accounts_survive_a_restart(self):
        teacher = await self.login('teacher')
        self.use(teacher)
        self.assertEqual((await self.client.get('/status')).status_code, 200)
        await self.start()
        state = (await self.client.get('/auth/state')).json()
        self.assertEqual((state['initialized'], state['authenticated'], state['accounts']),
                         (True, False, list(ACCOUNTS)))
        self.assertEqual((await self.client.post('/auth/login?username=teacher',
                                                  content=secret(WRONG))).status_code, 401)
        self.assertEqual((await self.client.post('/auth/login?username=teacher',
                                                  content=secret('teacher'))).status_code, 200)
        self.assertEqual((await self.client.post('/auth/login?username=student',
                                                  content=secret('student'))).status_code, 200)

    async def test_unreadable_account_file_is_reported(self):
        self.path.write_text('{not json')
        await self.start()
        state = (await self.client.get('/auth/state')).json()
        self.assertEqual((state['initialized'], state['loadError'], state['accounts']), (False, True, []))
        r = await self.client.post('/auth/login?username=teacher', content=secret('teacher'))
        self.assertEqual((r.status_code, r.json()['detail']), (503, UNAVAILABLE))

    async def test_legacy_admin_file_is_replaced_by_the_two_accounts(self):
        self.path.write_text(json.dumps({
            'version': 1, 'username': 'admin', 'algorithm': 'pbkdf2_sha256',
            'iterations': 600_000, 'salt': 'AAAAAAAAAAAAAAAAAAAAAA==',
            'hash': 'AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA='}))
        await self.start()
        state = (await self.client.get('/auth/state')).json()
        self.assertEqual((state['initialized'], state['accounts']), (True, list(ACCOUNTS)))
        self.assertEqual(json.loads(self.path.read_bytes())['version'], 2)
        old = await self.client.post('/auth/login?username=admin', content=secret('admin'))
        self.assertEqual((old.status_code, old.json()['detail']), (401, '账号或密码不正确。'))
        self.assertEqual((await self.client.post('/auth/login?username=teacher',
                                                  content=secret('teacher'))).status_code, 200)


class AccountStoreTests(unittest.TestCase):
    def test_concurrent_first_load_creates_one_valid_file(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        store = AccountStore(Path(folder.name) / 'account.json')
        barrier = threading.Barrier(8)
        errors = []

        def attempt():
            barrier.wait()
            try:
                records = store.ensure()
                if list(records) != list(ACCOUNTS):
                    errors.append(list(records))
            except Exception as exc:  # noqa: BLE001 - the test records every failure
                errors.append(exc)

        threads = [threading.Thread(target=attempt) for _ in range(8)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()
        self.assertEqual(errors, [])
        records = store.load()
        self.assertEqual(list(records), list(ACCOUNTS))
        for name in ACCOUNTS:
            self.assertTrue(store.verify(records[name], name.encode('utf-8')))
            self.assertFalse(store.verify(records[name], WRONG.encode('utf-8')))
