"""The bound admin account: hashed password, backend-issued tokens, gated endpoints."""
import json
import tempfile
import threading
import unittest
from pathlib import Path

import httpx

from backend.accounts import AccountStore, AlreadyInitialized
from backend.api import create_app
from backend.vault import dpapi

SESSION = {'X-FinEdu-Session': 'test-session'}
PASSWORD = 'demo-admin-pass'
WRONG = 'demo-admin-wrong'
RULE = '密码长度需为 8–128 位，且不含控制字符。'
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

    async def setup(self, password=PASSWORD):
        r = await self.client.post('/auth/setup', content=secret(password))
        self.assertEqual(r.status_code, 201, r.text)
        return r.json()['token']

    def use(self, token):
        self.client.headers['X-FinEdu-Auth'] = token

    async def test_first_run_binds_admin_and_stores_only_a_hash(self):
        state = (await self.client.get('/auth/state')).json()
        self.assertEqual((state['initialized'], state['authenticated'], state['loadError']),
                         (False, False, False))
        token = await self.setup()
        state = (await self.client.get('/auth/state', headers={'X-FinEdu-Auth': token})).json()
        self.assertEqual(state, {'initialized': True, 'authenticated': True, 'loadError': False})
        raw = self.path.read_bytes()
        self.assertNotIn(PASSWORD.encode(), raw)
        self.assertNotIn(PASSWORD.encode('utf-16-le'), raw)
        record = json.loads(raw)
        self.assertEqual((record['username'], record['algorithm']), ('admin', 'pbkdf2_sha256'))
        self.assertGreaterEqual(record['iterations'], 100_000)
        self.assertNotIn('password', record)
        self.assertEqual(len(record['salt']), 24)
        self.assertEqual(len(record['hash']), 44)
        again = await self.client.post('/auth/setup', content=secret(WRONG))
        self.assertEqual((again.status_code, again.json()['detail']),
                         (409, '管理员账户已存在，请直接登录。'))

    async def test_login_checks_the_password(self):
        await self.setup()
        wrong = await self.client.post('/auth/login', content=secret(WRONG))
        self.assertEqual((wrong.status_code, wrong.json()['detail']), (401, '账号或密码不正确。'))
        self.assertNotIn(WRONG.encode(), wrong.content)
        right = await self.client.post('/auth/login', content=secret(PASSWORD))
        self.assertEqual(right.status_code, 200)
        self.assertEqual(right.json()['username'], 'admin')
        self.assertNotIn(PASSWORD.encode(), right.content)
        self.use(right.json()['token'])
        self.assertEqual((await self.client.get('/status')).status_code, 200)

    async def test_protected_endpoints_need_the_token(self):
        for method, path in [('GET', '/status'), ('GET', '/models'), ('GET', '/jobs/none'),
                             ('POST', '/jobs'), ('DELETE', '/auth/logout')]:
            body = b'' if method in ('POST', 'PUT') else None
            r = await self.client.request(method, path, content=body)
            self.assertEqual((r.status_code, r.json()['detail']), (401, '请先登录。'), path)
        self.assertEqual((await self.client.get('/auth/state')).status_code, 200)

    async def test_logout_drops_the_token(self):
        self.use(await self.setup())
        self.assertEqual((await self.client.delete('/auth/logout')).json(), {'authenticated': False})
        self.assertEqual((await self.client.get('/status')).status_code, 401)

    async def test_password_policy_is_enforced_before_anything_is_stored(self):
        for bad in [secret('short12'), secret('x' * 129), secret('pass\tword12'),
                    envelope(b'\x00'), envelope(b'\x00\xd8' + b'a' * 20)]:
            r = await self.client.post('/auth/setup', content=bad)
            self.assertEqual((r.status_code, r.json()['detail']), (400, RULE))
        r = await self.client.post('/auth/setup', content=b'not-a-dpapi-blob')
        self.assertEqual((r.status_code, r.json()['detail']), (400, '密码解密失败，请重新输入。'))
        self.assertFalse(self.path.exists())
        self.assertEqual((await self.client.get('/auth/state')).json()['initialized'], False)
        self.assertEqual((await self.client.post('/auth/setup', content=secret(PASSWORD))).status_code, 201)

    async def test_repeated_failures_lock_the_login(self):
        await self.setup()
        for _ in range(5):
            r = await self.client.post('/auth/login', content=secret(WRONG))
            self.assertEqual(r.status_code, 401)
        r = await self.client.post('/auth/login', content=secret(PASSWORD))
        self.assertEqual((r.status_code, r.json()['detail']), (429, '登录尝试过多，请稍后再试。'))

    async def test_account_survives_a_restart(self):
        await self.setup()
        await self.start()
        state = (await self.client.get('/auth/state')).json()
        self.assertEqual((state['initialized'], state['authenticated']), (True, False))
        self.assertEqual((await self.client.post('/auth/login', content=secret(WRONG))).status_code, 401)
        self.assertEqual((await self.client.post('/auth/login', content=secret(PASSWORD))).status_code, 200)

    async def test_unreadable_account_file_is_reported(self):
        self.path.write_text('{"username": "admin"}')
        await self.start()
        state = (await self.client.get('/auth/state')).json()
        self.assertEqual((state['initialized'], state['loadError']), (False, True))
        r = await self.client.post('/auth/setup', content=secret(PASSWORD))
        self.assertEqual((r.status_code, r.json()['detail']), (503, UNAVAILABLE))
        r = await self.client.post('/auth/login', content=secret(PASSWORD))
        self.assertEqual((r.status_code, r.json()['detail']), (503, UNAVAILABLE))


class AccountStoreTests(unittest.TestCase):
    def test_concurrent_setup_binds_exactly_one_account(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        store = AccountStore(Path(folder.name) / 'account.json')
        passwords = [f'race-password-{i}'.encode('utf-8') for i in range(8)]
        barrier = threading.Barrier(len(passwords))
        winners = []

        def attempt(password):
            barrier.wait()
            try:
                store.initialize(password)
            except AlreadyInitialized:
                return
            winners.append(password)

        threads = [threading.Thread(target=attempt, args=(p,)) for p in passwords]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()
        self.assertEqual(len(winners), 1)
        record = store.load()
        self.assertTrue(store.verify(record, winners[0]))
        for other in passwords:
            if other != winners[0]:
                self.assertFalse(store.verify(record, other))
