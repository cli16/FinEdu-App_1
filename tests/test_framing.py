"""Raw HTTP checks against a real uvicorn socket.

The in-process ASGI tests cannot see transfer framing, so the chunked-body guard is
verified here through h11.
"""
import json
import socket
import tempfile
import threading
import time
import unittest
from pathlib import Path

import httpx
import uvicorn

from backend.accounts import AccountStore
from backend.api import create_app
from backend.vault import dpapi

PASSWORD = 'teacher'
ENVELOPE = dpapi(PASSWORD.encode('utf-16-le'), decrypt=False)


def raw_request(port, method, path, headers, body=b''):
    head = f'{method} {path} HTTP/1.1\r\nHost: 127.0.0.1\r\nConnection: close\r\n'
    head += ''.join(f'{key}: {value}\r\n' for key, value in headers.items()) + '\r\n'
    with socket.create_connection(('127.0.0.1', port), timeout=5) as sock:
        sock.sendall(head.encode() + body)
        chunks = []
        while data := sock.recv(65536):
            chunks.append(data)
    return b''.join(chunks)


class EmptyVault:
    def load(self, entropy):
        return None

    def replace(self, key, entropy):
        pass


class FramingTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.folder = tempfile.TemporaryDirectory()
        app = create_app('test-session', EmptyVault(),
                         accounts=AccountStore(Path(cls.folder.name) / 'account.sqlite3'))
        config = uvicorn.Config(app, host='127.0.0.1', port=0, log_level='critical',
                                access_log=False, ws='none', proxy_headers=False)
        cls.server = uvicorn.Server(config)
        cls.thread = threading.Thread(target=cls.server.run, daemon=True)
        cls.thread.start()
        deadline = time.monotonic() + 10
        while not cls.server.started and time.monotonic() < deadline:
            time.sleep(0.02)
        if not cls.server.started:
            raise RuntimeError('uvicorn did not start')
        cls.port = cls.server.servers[0].sockets[0].getsockname()[1]
        raw = raw_request(cls.port, 'POST', '/auth/login?username=teacher', {
            'X-FinEdu-Session': 'test-session',
            'Content-Length': str(len(ENVELOPE)),
        }, ENVELOPE)
        if not raw.startswith(b'HTTP/1.1 200'):
            raise RuntimeError('teacher login failed: ' + raw[:200].decode('latin1'))
        cls.token = json.loads(raw.split(b'\r\n\r\n', 1)[1])['token']

    @classmethod
    def tearDownClass(cls):
        cls.server.should_exit = True
        cls.thread.join(5)
        cls.folder.cleanup()

    def request(self, method, path, headers, body=b''):
        return raw_request(self.port, method, path, headers, body)

    def test_chunked_with_small_declared_length_is_rejected(self):
        raw = self.request('POST', '/jobs', {
            'X-FinEdu-Session': 'test-session',
            'Content-Length': '10',
            'Transfer-Encoding': 'chunked',
        }, b'0\r\n\r\n')
        self.assertTrue(raw.startswith(b'HTTP/1.1 413'), raw[:80])
        self.assertIn(b'cache-control: no-store', raw.lower())

    def test_plain_chunked_is_rejected(self):
        raw = self.request('POST', '/jobs', {
            'X-FinEdu-Session': 'test-session',
            'Transfer-Encoding': 'chunked',
        }, b'0\r\n\r\n')
        self.assertTrue(raw.startswith(b'HTTP/1.1 413'), raw[:80])

    def test_post_body_cap_boundary(self):
        payload = json.dumps({'mode': 'quiz', 'prompt': 'x', 'model': 'm', 'effort': 'none'}).encode()
        body = payload + b' ' * (200_000 - len(payload))
        # At exactly 200_000 bytes the body reaches the handler, which rejects the missing key.
        raw = self.request('POST', '/jobs', {
            'X-FinEdu-Session': 'test-session',
            'X-FinEdu-Auth': self.token,
            'Content-Type': 'application/json',
            'Content-Length': str(len(body)),
        }, body)
        self.assertTrue(raw.startswith(b'HTTP/1.1 409'), raw[:120])
        self.assertIn(b'cache-control: no-store', raw.lower())
        # One byte over the cap is rejected from the declared length before the body is buffered.
        raw = self.request('POST', '/jobs', {
            'X-FinEdu-Session': 'test-session',
            'Content-Type': 'application/json',
            'Content-Length': '200001',
        })
        self.assertTrue(raw.startswith(b'HTTP/1.1 413'), raw[:120])

    def test_plain_request_still_works(self):
        raw = self.request('GET', '/status', {'X-FinEdu-Session': 'test-session',
                                              'X-FinEdu-Auth': self.token})
        self.assertTrue(raw.startswith(b'HTTP/1.1 200'), raw[:80])
        self.assertIn(b'"configured":false', raw.replace(b' ', b''))

    def test_protected_route_requires_the_account_token(self):
        raw = self.request('GET', '/status', {'X-FinEdu-Session': 'test-session'})
        self.assertTrue(raw.startswith(b'HTTP/1.1 401'), raw[:80])
        self.assertIn(b'cache-control: no-store', raw.lower())
