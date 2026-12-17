"""Sharing API v1: list, bounded upload, download, withdraw and isolation rules."""
import base64
import hashlib
import io
import json
import tempfile
import unittest
import zipfile
from datetime import datetime
from pathlib import Path

import httpx

from backend.accounts import AccountStore
from backend.api import create_app
from backend.vault import dpapi

SESSION = {'X-FinEdu-Session': 'test-session'}
SHARE = '/sharing/v1'


class EmptyVault:
    def load(self, entropy):
        return None

    def replace(self, key, entropy):
        pass


def envelope(value: bytes) -> bytes:
    return dpapi(value, decrypt=False)


def secret(text: str) -> bytes:
    return envelope(text.encode('utf-16-le'))


def docx_bytes():
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, 'w') as archive:
        archive.writestr('[Content_Types].xml', '<Types/>')
        archive.writestr('word/document.xml', '<document/>')
    return buffer.getvalue()


class SharingTests(unittest.IsolatedAsyncioTestCase):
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
                                   content=secret(username if password is None else password))
        self.assertEqual(r.status_code, 200, r.text)
        self.client.headers['X-FinEdu-Auth'] = r.json()['token']
        return r.json()['token']

    def use(self, token):
        self.client.headers['X-FinEdu-Auth'] = token

    async def create_ticket(self, content, file_name='note.md', kind='document',
                            title='Notes', description='', sha=None, size=None):
        meta = {
            'kind': kind, 'title': title, 'description': description,
            'fileName': file_name, 'size': len(content) if size is None else size,
            'sha256': hashlib.sha256(content).hexdigest() if sha is None else sha,
        }
        return await self.client.post(f'{SHARE}/uploads', json=meta)

    async def put_part(self, upload_id, index, chunk):
        return await self.client.post(
            f'{SHARE}/uploads/{upload_id}/parts/{index}', content=chunk,
            headers={'Content-Type': 'application/octet-stream'})

    async def complete(self, upload_id):
        return await self.client.post(f'{SHARE}/uploads/{upload_id}/complete', content=b'')

    async def publish(self, content=b'# Notes\n', file_name='note.md', kind='document',
                      title='Notes', description=''):
        created = await self.create_ticket(content, file_name, kind, title, description)
        self.assertEqual(created.status_code, 201, created.text)
        upload_id = created.json()['uploadId']
        for index, offset in enumerate(range(0, len(content), 192_000)):
            part = await self.put_part(upload_id, index, content[offset:offset + 192_000])
            self.assertEqual(part.status_code, 204, part.text)
        done = await self.complete(upload_id)
        self.assertEqual(done.status_code, 204, done.text)
        listing = (await self.client.get(f'{SHARE}/resources')).json()
        return next(item for item in listing['items'] if item['title'] == title)

    async def test_requires_authentication_and_no_store(self):
        r = await self.client.get(f'{SHARE}/resources', headers={'X-FinEdu-Auth': ''})
        self.assertEqual(r.status_code, 401)
        await self.login('teacher')
        r = await self.client.get(f'{SHARE}/resources')
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r.headers['cache-control'], 'no-store')
        self.assertTrue(r.headers['content-type'].startswith('application/json'))
        self.assertEqual(r.json(), {'items': [], 'nextCursor': None})
        r = await self.client.get(f'{SHARE}/resources', headers={'Origin': 'http://evil'})
        self.assertEqual(r.status_code, 403)
        r = await self.client.get(f'{SHARE}/resources', headers={'X-FinEdu-Session': 'wrong'})
        self.assertEqual(r.status_code, 403)

    async def test_publish_list_download_and_mine(self):
        teacher = await self.login('teacher')
        content = '# Skill\nUse this carefully.\n'.encode('utf-8')
        skill = await self.publish(content, 'skill.md', 'skill', 'Helper skill', 'described')
        self.assertRegex(skill['id'], r'^[A-Za-z0-9_-]{1,80}$')
        self.assertEqual(skill['sha256'], hashlib.sha256(content).hexdigest())
        self.assertEqual((skill['author'], skill['role'], skill['mine']), ('teacher', 'teacher', True))
        datetime.fromisoformat(skill['createdAt'])

        student = await self.login('student')
        listing = (await self.client.get(f'{SHARE}/resources')).json()
        self.assertEqual(len(listing['items']), 1)
        item = listing['items'][0]
        self.assertEqual((item['mine'], item['role'], item['author']), (False, 'teacher', 'teacher'))
        r = await self.client.get(f"{SHARE}/resources/{skill['id']}/content")
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r.headers['content-type'], 'application/octet-stream')
        self.assertEqual(int(r.headers['content-length']), len(content))
        self.assertEqual(r.content, content)
        # Only the publisher may withdraw.
        self.assertEqual((await self.client.delete(f"{SHARE}/resources/{skill['id']}")).status_code, 403)
        self.use(teacher)
        self.assertEqual((await self.client.delete(f"{SHARE}/resources/{skill['id']}")).status_code, 204)
        self.assertEqual((await self.client.get(f"{SHARE}/resources/{skill['id']}/content")).status_code, 404)
        self.assertEqual((await self.client.delete(f"{SHARE}/resources/{skill['id']}")).status_code, 404)
        self.assertEqual((await self.client.get(f'{SHARE}/resources')).json()['items'], [])

    async def test_registered_student_shares_with_actual_username(self):
        password = '课本-Pass!'
        r = await self.client.post('/auth/register', json={
            'username': 'sharer_01', 'email': 'sharer@example.org',
            'password': base64.b64encode(secret(password)).decode()})
        self.assertEqual(r.status_code, 201, r.text)
        await self.login('teacher')
        teacher_item = await self.publish(b'# Teacher\n', title='Teacher notes')

        await self.login('sharer_01', password)
        item = await self.publish(b'# Student\n', title='Student notes')
        self.assertEqual((item['author'], item['role'], item['mine']),
                         ('sharer_01', 'student', True))
        mine = (await self.client.get(f'{SHARE}/resources', params={'mine': 'true'})).json()
        self.assertEqual([entry['id'] for entry in mine['items']], [item['id']])
        # Another registered student can read it, but cannot withdraw it.
        r = await self.client.post('/auth/register', json={
            'username': 'reader_02', 'email': 'reader@example.org',
            'password': base64.b64encode(secret(password)).decode()})
        self.assertEqual(r.status_code, 201, r.text)
        await self.login('reader_02', password)
        listing = (await self.client.get(f'{SHARE}/resources')).json()
        shared = {entry['id']: entry for entry in listing['items']}
        self.assertEqual((shared[item['id']]['author'], shared[item['id']]['role'],
                          shared[item['id']]['mine']), ('sharer_01', 'student', False))
        self.assertTrue(shared[teacher_item['id']]['mine'] is False)
        self.assertEqual((await self.client.get(
            f"{SHARE}/resources/{item['id']}/content")).content, b'# Student\n')
        self.assertEqual((await self.client.delete(
            f"{SHARE}/resources/{item['id']}")).status_code, 403)
        await self.login('sharer_01', password)
        self.assertEqual((await self.client.delete(
            f"{SHARE}/resources/{item['id']}")).status_code, 204)

    async def test_filters_and_binding_of_cursor(self):
        await self.login('teacher')
        first = await self.publish(b'# A\n', 'a.md', 'document', 'Alpha', 'first item')
        second = await self.publish(b'# B\n', 'b.md', 'document', 'Beta', 'second item')
        await self.login('student')
        third = await self.publish(b'# C\n', 'c.txt', 'document', 'Gamma', 'third item')
        listing = (await self.client.get(f'{SHARE}/resources')).json()
        self.assertEqual([i['id'] for i in listing['items']], [third['id'], second['id'], first['id']])
        self.assertEqual([i['mine'] for i in listing['items']], [True, False, False])

        mine = (await self.client.get(f'{SHARE}/resources?mine=true')).json()
        self.assertEqual([i['id'] for i in mine['items']], [third['id']])
        by_query = (await self.client.get(f'{SHARE}/resources?q=ALPHA')).json()
        self.assertEqual([i['id'] for i in by_query['items']], [first['id']])
        by_author = (await self.client.get(f'{SHARE}/resources?q=teacher')).json()
        self.assertEqual([i['id'] for i in by_author['items']], [second['id'], first['id']])
        self.assertEqual((await self.client.get(f'{SHARE}/resources?kind=skill')).json()['items'], [])
        documents = (await self.client.get(f'{SHARE}/resources?kind=document')).json()['items']
        self.assertEqual([i['id'] for i in documents], [third['id'], second['id'], first['id']])

        page = await self.client.get(f'{SHARE}/resources?limit=2')
        self.assertEqual(len(page.json()['items']), 2)
        cursor = page.json()['nextCursor']
        self.assertIsInstance(cursor, str)
        self.assertLessEqual(len(cursor), 512)
        self.assertNotIn(self.client.headers['X-FinEdu-Auth'], cursor)
        rest = (await self.client.get(f'{SHARE}/resources', params={'limit': 2, 'cursor': cursor})).json()
        self.assertEqual([i['id'] for i in rest['items']], [first['id']])
        self.assertIsNone(rest['nextCursor'])

        for bad in ('bad', cursor[:-2] + 'xx', 'a' * 513,
                    None):
            params = {'cursor': bad if bad is not None else cursor, 'kind': 'document'}
            if bad is None:
                params['mine'] = 'true'
            r = await self.client.get(f'{SHARE}/resources', params=params)
            self.assertEqual(r.status_code, 422, params)

        # A cursor issued to student cannot be used after switching back to teacher.
        await self.login('teacher')
        r = await self.client.get(f'{SHARE}/resources', params={'cursor': cursor})
        self.assertEqual(r.status_code, 422)

    async def test_page_limit_and_invalid_queries(self):
        await self.login('teacher')
        for index in range(3):
            await self.publish(f'# {index}\n'.encode(), f'{index}.md', title=f'Item {index}')
        r = await self.client.get(f'{SHARE}/resources?limit=1')
        self.assertEqual(len(r.json()['items']), 1)
        self.assertIsNotNone(r.json()['nextCursor'])
        r = await self.client.get(f'{SHARE}/resources?limit=100')
        self.assertEqual(len(r.json()['items']), 3)
        self.assertIsNone(r.json()['nextCursor'])
        for query in ('limit=0', 'limit=101', 'limit=x', 'limit=', 'mine=yes', 'kind=bad',
                      'q=' + 'a' * 81):
            self.assertEqual((await self.client.get(f'{SHARE}/resources?{query}')).status_code,
                             422, query)
        self.assertEqual((await self.client.get(
            f'{SHARE}/resources', params={'q': '😀' * 40})).status_code, 200)

    async def test_metadata_validation_and_unknown_author_rejected(self):
        await self.login('teacher')
        good = {
            'kind': 'document', 'title': '  Title  ', 'description': '',
            'fileName': 'report.txt', 'size': 2, 'sha256': 'A' * 64,
        }
        extra = dict(good, author='student')
        self.assertEqual((await self.client.post(f'{SHARE}/uploads', json=extra)).status_code, 422)
        for key, value in [('kind', 'image'), ('title', '   '), ('title', 'a' * 81),
                           ('description', 'a' * 501), ('fileName', '../x.md'),
                           ('fileName', 'a/b.md'), ('fileName', 'CON.txt'),
                           ('fileName', 'file. '), ('fileName', '.md'),
                           ('fileName', 'x.exe'), ('size', 0), ('size', 20_971_521),
                           ('size', True), ('size', 1.0), ('sha256', 'a' * 63)]:
            payload = dict(good, **{key: value})
            self.assertEqual((await self.client.post(f'{SHARE}/uploads', json=payload)).status_code,
                             422, (key, value))
        self.assertEqual((await self.client.post(
            f'{SHARE}/uploads', content=b'{bad', headers={'Content-Type': 'application/json'})).status_code, 422)
        duplicate = ('{"kind":"document","kind":"document","title":"T","description":"",'
                     '"fileName":"a.md","size":1,"sha256":"' + 'a' * 64 + '"}').encode()
        self.assertEqual((await self.client.post(
            f'{SHARE}/uploads', content=duplicate,
            headers={'Content-Type': 'application/json'})).status_code, 422)
        r = await self.create_ticket(b'ab', 'note.md', title='  Title  ', sha='B' * 64)
        self.assertEqual(r.status_code, 201)
        self.assertEqual((await self.client.post(f'{SHARE}/uploads',
                                                 json=dict(good, fileName='a.exe'))).status_code, 422)
        skills = await self.create_ticket(b'ab', 'note.pdf', kind='skill')
        self.assertEqual(skills.status_code, 422)

    async def test_upload_sizes_parts_and_idempotency(self):
        await self.login('teacher')
        for size in (3, 192_000):
            content = b'a' * size
            ticket = await self.create_ticket(content, 'big.txt')
            self.assertEqual(ticket.status_code, 201)
            upload_id = ticket.json()['uploadId']
            parts = (size + 191_999) // 192_000
            for index in range(parts):
                r = await self.put_part(upload_id, index, content[index * 192_000:(index + 1) * 192_000])
                self.assertEqual(r.status_code, 204)
            self.assertEqual((await self.complete(upload_id)).status_code, 204)
        # 192001 bytes span two parts; max 20971520 is accepted as a ticket.
        ticket = await self.create_ticket(b'b' * 192_001, 'two.txt')
        upload_id = ticket.json()['uploadId']
        self.assertEqual((await self.put_part(upload_id, 1, b'b')).status_code, 409)
        self.assertEqual((await self.put_part(upload_id, 0, b'b' * 192_000)).status_code, 204)
        self.assertEqual((await self.put_part(upload_id, 0, b'b' * 192_000)).status_code, 204)
        self.assertEqual((await self.put_part(upload_id, 0, b'c' * 192_000)).status_code, 409)
        self.assertEqual((await self.put_part(upload_id, 0, b'b' * 200_000)).status_code, 413)
        self.assertEqual((await self.complete(upload_id)).status_code, 409)
        self.assertEqual((await self.put_part(upload_id, 1, b'')).status_code, 422)
        self.assertEqual((await self.put_part(upload_id, 1, b'b')).status_code, 204)
        self.assertEqual((await self.complete(upload_id)).status_code, 204)
        self.assertEqual((await self.complete(upload_id)).status_code, 204)
        listing = (await self.client.get(f'{SHARE}/resources')).json()
        self.assertEqual(len([i for i in listing['items'] if i['size'] == 192_001]), 1)
        max_ticket = await self.create_ticket(b'', 'max.txt', size=20_971_520,
                                              sha='c' * 64)
        self.assertEqual(max_ticket.status_code, 201)

    async def test_part_and_complete_validation(self):
        await self.login('teacher')
        content = b'hello'
        ticket = (await self.create_ticket(content, 'note.txt')).json()['uploadId']
        self.assertEqual((await self.put_part(ticket, 1, b'o')).status_code, 409)
        self.assertEqual((await self.put_part(ticket, 0, b'hell')).status_code, 422)
        self.assertEqual((await self.put_part(ticket, 0, b'hello!')).status_code, 422)
        self.assertEqual((await self.client.post(
            f'{SHARE}/uploads/{ticket}/parts/0', content=b'hello',
            headers={'Content-Type': 'text/plain'})).status_code, 422)
        self.assertEqual((await self.client.post(
            f'{SHARE}/uploads/{ticket}/complete', content=b'x')).status_code, 422)
        self.assertEqual((await self.complete(ticket)).status_code, 409)
        self.assertEqual((await self.put_part(ticket, 0, b'hello')).status_code, 204)
        self.assertEqual((await self.complete(ticket)).status_code, 204)
        self.assertEqual((await self.complete(ticket)).status_code, 204)
        self.assertEqual((await self.client.get(f'{SHARE}/resources')).json()['items'][0]['size'], 5)
        # Hash mismatch fails the ticket and publishes nothing.
        bad = (await self.create_ticket(content, 'note.txt', sha='0' * 64)).json()['uploadId']
        self.assertEqual((await self.put_part(bad, 0, content)).status_code, 204)
        self.assertEqual((await self.complete(bad)).status_code, 422)
        self.assertEqual((await self.complete(bad)).status_code, 409)
        self.assertEqual((await self.client.get(f'{SHARE}/resources')).json()['items'][0]['size'], 5)
        # Another user cannot use the ticket.
        await self.login('student')
        self.assertEqual((await self.put_part(bad, 0, content)).status_code, 404)
        self.assertEqual((await self.complete(bad)).status_code, 404)
        self.assertEqual((await self.put_part('missing', 0, b'x')).status_code, 404)

    async def test_max_size_publish_and_download(self):
        await self.login('teacher')
        size = 20_971_520
        content = b'a' * size
        ticket = (await self.create_ticket(content, 'max.txt')).json()['uploadId']
        for index, offset in enumerate(range(0, size, 192_000)):
            part = content[offset:offset + 192_000]
            self.assertEqual((await self.put_part(ticket, index, part)).status_code, 204, index)
        self.assertEqual((await self.complete(ticket)).status_code, 204)
        listing = (await self.client.get(f'{SHARE}/resources')).json()['items']
        self.assertEqual((len(listing), listing[0]['size']), (1, size))
        r = await self.client.get(f"{SHARE}/resources/{listing[0]['id']}/content")
        self.assertEqual(r.status_code, 200)
        self.assertEqual(int(r.headers['content-length']), size)
        self.assertEqual(len(r.content), size)
        self.assertEqual(hashlib.sha256(r.content).hexdigest(), listing[0]['sha256'])

    async def test_file_content_validation(self):
        await self.login('teacher')
        cases = [
            (b'%PDF-1.4\n...\n%%EOF\n', 'ok.pdf'),
            (b'%PDF-1.4\n...\n', 'fake.pdf'),
            (b'not a zip', 'fake.docx'),
            (b'bad\x00text', 'binary.md'),
            (b'\xff\xfe\x00', 'bad.txt'),
            (docx_bytes(), 'ok.docx'),
        ]
        for content, name in cases:
            ticket = (await self.create_ticket(content, name)).json()['uploadId']
            self.assertEqual((await self.put_part(ticket, 0, content)).status_code, 204, name)
            code = (await self.complete(ticket)).status_code
            if name.startswith('ok.'):
                self.assertEqual(code, 204, name)
            else:
                self.assertEqual(code, 422, name)
        listing = (await self.client.get(f'{SHARE}/resources')).json()['items']
        self.assertEqual(sorted(i['fileName'] for i in listing), ['ok.docx', 'ok.pdf'])
        r = await self.client.get(f"{SHARE}/resources/{listing[0]['id']}/content")
        self.assertEqual(r.status_code, 200)

    async def test_abandoned_upload_cleared_on_logout_and_session_bound(self):
        teacher = await self.login('teacher')
        ticket = (await self.create_ticket(b'abc', 'a.txt')).json()['uploadId']
        self.assertEqual((await self.client.delete('/auth/logout')).status_code, 200)
        self.assertEqual((await self.client.get(f'{SHARE}/resources')).status_code, 401)
        student = await self.login('student')
        self.assertEqual((await self.put_part(ticket, 0, b'abc')).status_code, 404)
        self.assertEqual((await self.complete(ticket)).status_code, 404)
        teacher = await self.login('teacher')
        self.assertEqual((await self.put_part(ticket, 0, b'abc')).status_code, 404)
        self.assertEqual((await self.complete(ticket)).status_code, 404)
        # A new upload's ticket does not accept a different session for the same user.
        ticket2 = (await self.create_ticket(b'abc', 'a.txt')).json()['uploadId']
        self.use(student)
        self.assertEqual((await self.put_part(ticket2, 0, b'abc')).status_code, 404)
        self.use(teacher)
        self.assertEqual((await self.put_part(ticket2, 0, b'abc')).status_code, 204)


if __name__ == '__main__':
    unittest.main()
