"""Runtime link re-checks for the local sharing store (P2-011).

A store that started healthy can still have `sharing`, `resources`, `tmp` or an individual
stored file swapped for a symlink or Windows junction while the backend keeps running. Every
disk-touching sharing operation must refuse such links inside the service lock, never read or
modify the external target, and recover on the next request once the real path is back.
"""
import contextlib
import hashlib
import json
import os
import shutil
import stat
import tempfile
import unittest
from contextlib import suppress
from pathlib import Path

import httpx

from backend.accounts import AccountStore
from backend.api import create_app
from backend.vault import dpapi

SHARE = '/sharing/v1'
MSG_LOGIN = '请先登录。'
MSG_STORAGE = '共享文件暂时不可用，请稍后重试。'


class EmptyVault:
    def load(self, entropy):
        return None

    def replace(self, key, entropy):
        pass


def secret(text: str) -> bytes:
    return dpapi(text.encode('utf-16-le'), decrypt=False)


def make_dir_link(link: Path, target: Path) -> bool:
    """Create a directory symlink (POSIX) or junction (Windows); False if unsupported here."""
    try:
        if os.name == 'nt':
            import _winapi
            _winapi.CreateJunction(str(target), str(link))
        else:
            os.symlink(target, link, target_is_directory=True)
    except (OSError, ImportError, AttributeError):
        return False
    return True


def make_file_link(link: Path, target: Path) -> bool:
    """Create a file symlink; False when this host lacks the privilege/feature."""
    try:
        os.symlink(target, link, target_is_directory=False)
    except (OSError, NotImplementedError):
        return False
    return True


def remove_link(link: Path) -> None:
    """Remove a symlink or junction without touching its target."""
    try:
        os.unlink(link)
    except OSError:
        os.rmdir(link)


def tree_snapshot(root: Path) -> dict[str, object]:
    """Every entry below root with its bytes; proves nothing outside the data root changed."""
    snapshot: dict[str, object] = {}
    for current, dirs, files in os.walk(root, followlinks=False):
        current_path = Path(current)
        for name in dirs:
            snapshot[(current_path / name).relative_to(root).as_posix()] = '<dir>'
        for name in files:
            path = current_path / name
            snapshot[path.relative_to(root).as_posix()] = path.read_bytes()
    return snapshot


def make_tree_writable(root) -> None:
    for current, dirs, files in os.walk(root, topdown=False):
        for name in files:
            with suppress(OSError):
                os.chmod(os.path.join(current, name), stat.S_IWRITE | stat.S_IREAD)
        for name in dirs:
            with suppress(OSError):
                os.chmod(os.path.join(current, name),
                         stat.S_IWRITE | stat.S_IREAD | stat.S_IEXEC)
    with suppress(OSError):
        os.chmod(root, stat.S_IWRITE | stat.S_IREAD | stat.S_IEXEC)


class SharingRuntimeLinkTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.folder = tempfile.TemporaryDirectory()
        self.addCleanup(self.folder.cleanup)
        self.addCleanup(make_tree_writable, self.folder.name)
        self.base = Path(self.folder.name)
        self.account = self.base / 'account.json'
        self.root = self.base / 'sharing'
        self._stack = contextlib.AsyncExitStack()
        self.addAsyncCleanup(self._stack.aclose)
        api = create_app('runtime-link-session', EmptyVault(), httpx.MockTransport(None),
                         AccountStore(self.account))
        await self._stack.enter_async_context(api.router.lifespan_context(api))
        self.client = await self._stack.enter_async_context(httpx.AsyncClient(
            base_url='http://test', transport=httpx.ASGITransport(app=api),
            headers={'X-FinEdu-Session': 'runtime-link-session'}))
        await self.login('teacher')

    async def login(self, username='teacher'):
        r = await self.client.post(f'/auth/login?username={username}', content=secret(username))
        self.assertEqual(r.status_code, 200, r.text)
        self.client.headers['X-FinEdu-Auth'] = r.json()['token']

    async def items(self):
        r = await self.client.get(f'{SHARE}/resources')
        self.assertEqual(r.status_code, 200, r.text)
        return r.json()['items']

    async def create_ticket(self, content: bytes, file_name: str, title: str):
        meta = {
            'kind': 'document', 'title': title, 'description': '',
            'fileName': file_name, 'size': len(content),
            'sha256': hashlib.sha256(content).hexdigest(),
        }
        created = await self.client.post(f'{SHARE}/uploads', json=meta)
        self.assertEqual(created.status_code, 201, created.text)
        return created.json()['uploadId']

    async def put_part(self, upload_id: str, index: int, chunk: bytes):
        return await self.client.post(
            f'{SHARE}/uploads/{upload_id}/parts/{index}', content=chunk,
            headers={'Content-Type': 'application/octet-stream'})

    async def publish(self, content: bytes, file_name: str = 'note.md', title: str = 'Notes'):
        upload_id = await self.create_ticket(content, file_name, title)
        for index, offset in enumerate(range(0, len(content), 192_000)):
            part = await self.put_part(upload_id, index, content[offset:offset + 192_000])
            self.assertEqual(part.status_code, 204, part.text)
        done = await self.client.post(f'{SHARE}/uploads/{upload_id}/complete', content=b'')
        self.assertEqual(done.status_code, 204, done.text)
        return next(item for item in await self.items() if item['title'] == title)

    async def assert_all_routes_503(self, doc_id: str) -> None:
        """All six sharing routes refuse well-formed requests with the fixed 503 message."""
        meta = {'kind': 'document', 'title': 'Blocked', 'description': '',
                'fileName': 'blocked.md', 'size': 3,
                'sha256': hashlib.sha256(b'abc').hexdigest()}
        upload_id = 'up_' + '0' * 24
        calls = (
            ('GET', f'{SHARE}/resources', None, None),
            ('POST', f'{SHARE}/uploads', json.dumps(meta).encode('utf-8'),
             {'Content-Type': 'application/json'}),
            ('POST', f'{SHARE}/uploads/{upload_id}/parts/0', b'abc',
             {'Content-Type': 'application/octet-stream'}),
            ('POST', f'{SHARE}/uploads/{upload_id}/complete', b'', None),
            ('GET', f'{SHARE}/resources/{doc_id}/content', None, None),
            ('DELETE', f'{SHARE}/resources/{doc_id}', None, None),
        )
        for method, url, body, headers in calls:
            r = await self.client.request(method, url, content=body, headers=headers)
            self.assertEqual(r.status_code, 503, (method, url, r.text))
            self.assertEqual(r.json()['detail'], MSG_STORAGE, (method, url))

    # -- 1. resources directory replaced by a junction at runtime -----------------

    async def test_runtime_resources_junction_refused_and_recovers_without_restart(self):
        content = b'# Runtime resources link\n'
        doc = await self.publish(content, 'doc.md', 'Runtime Doc')
        resources = self.root / 'resources'
        real_backup = self.root / 'resources-real'
        outside = self.base / 'outside-resources'
        outside.mkdir()
        (outside / 'keep.txt').write_text('outside sentinel', encoding='utf-8')
        # Same-named files outside would satisfy read_resource's size/hash check if followed.
        original_meta = (resources / f'{doc["id"]}.json').read_bytes()
        (outside / f'{doc["id"]}.json').write_bytes(original_meta)
        (outside / f'{doc["id"]}.bin').write_bytes(content)
        outside_snapshot = tree_snapshot(outside)
        real_snapshot = tree_snapshot(resources)

        os.rename(resources, real_backup)
        if not make_dir_link(resources, outside):
            os.rename(real_backup, resources)
            self.skipTest('directory links are not supported on this host')
        self.assertTrue(resources.is_junction() or resources.is_symlink())

        # Identity is still checked before storage availability.
        r = await self.client.get(f'{SHARE}/resources', headers={'X-FinEdu-Auth': ''})
        self.assertEqual(r.status_code, 401)
        self.assertEqual(r.json()['detail'], MSG_LOGIN)
        await self.assert_all_routes_503(doc['id'])
        # Neither the external target nor the healthy real directory was read, written or cleaned.
        self.assertEqual(tree_snapshot(outside), outside_snapshot)
        self.assertEqual(tree_snapshot(real_backup), real_snapshot)
        self.assertTrue(resources.is_junction() or resources.is_symlink())

        # Removing the link restores service without restarting the backend.
        remove_link(resources)
        os.rename(real_backup, resources)
        self.assertEqual([i['id'] for i in await self.items()], [doc['id']])
        r = await self.client.get(f'{SHARE}/resources/{doc["id"]}/content')
        self.assertEqual(r.status_code, 200, r.text)
        self.assertEqual(r.content, content)
        fresh_content = b'# Published after recovery\n'
        fresh = await self.publish(fresh_content, 'fresh.md', 'Fresh Resources')
        r = await self.client.get(f'{SHARE}/resources/{fresh["id"]}/content')
        self.assertEqual(r.status_code, 200, r.text)
        self.assertEqual(r.content, fresh_content)
        self.assertEqual(tree_snapshot(outside), outside_snapshot)

    # -- 2. sharing root itself replaced by a junction at runtime ------------------

    async def test_runtime_sharing_root_junction_refused_and_recovers_without_restart(self):
        content = b'# Runtime root link\n'
        doc = await self.publish(content, 'root.md', 'Runtime Root')
        real_backup = self.base / 'sharing-real'
        outside = self.base / 'outside-root'
        (outside / 'resources').mkdir(parents=True)
        (outside / 'tmp').mkdir()
        (outside / 'keep.txt').write_text('outside root sentinel', encoding='utf-8')
        original_meta = (self.root / 'resources' / f'{doc["id"]}.json').read_bytes()
        (outside / 'resources' / f'{doc["id"]}.json').write_bytes(original_meta)
        (outside / 'resources' / f'{doc["id"]}.bin').write_bytes(content)
        (outside / 'tmp' / 'keep2.txt').write_text('outside tmp sentinel', encoding='utf-8')
        outside_snapshot = tree_snapshot(outside)
        real_snapshot = tree_snapshot(self.root)

        os.rename(self.root, real_backup)
        if not make_dir_link(self.root, outside):
            os.rename(real_backup, self.root)
            self.skipTest('directory links are not supported on this host')
        self.assertTrue(self.root.is_junction() or self.root.is_symlink())

        await self.assert_all_routes_503(doc['id'])
        self.assertEqual(tree_snapshot(outside), outside_snapshot)
        self.assertEqual(tree_snapshot(real_backup), real_snapshot)

        remove_link(self.root)
        os.rename(real_backup, self.root)
        self.assertEqual([i['id'] for i in await self.items()], [doc['id']])
        r = await self.client.get(f'{SHARE}/resources/{doc["id"]}/content')
        self.assertEqual(r.status_code, 200, r.text)
        self.assertEqual(r.content, content)
        fresh_content = b'# Published after root recovery\n'
        fresh = await self.publish(fresh_content, 'fresh.md', 'Fresh Root')
        r = await self.client.get(f'{SHARE}/resources/{fresh["id"]}/content')
        self.assertEqual(r.status_code, 200, r.text)
        self.assertEqual(r.content, fresh_content)
        self.assertEqual(tree_snapshot(outside), outside_snapshot)

    # -- 3. tmp directory replaced by a junction at runtime ------------------------

    async def test_runtime_tmp_junction_refused_and_recovers_without_restart(self):
        doc_content = b'# Doc with pending upload\n'
        doc = await self.publish(doc_content, 'doc.md', 'Doc')
        pending_content = b'abc'
        upload_id = await self.create_ticket(pending_content, 'pending.txt', 'Pending')
        part = await self.put_part(upload_id, 0, pending_content)
        self.assertEqual(part.status_code, 204, part.text)
        tmp = self.root / 'tmp'
        self.assertTrue(tmp.is_dir())
        real_backup = self.root / 'tmp-real'
        outside = self.base / 'outside-tmp'
        outside.mkdir()
        (outside / 'keep.txt').write_text('outside tmp sentinel', encoding='utf-8')
        outside_snapshot = tree_snapshot(outside)
        real_snapshot = tree_snapshot(tmp)

        os.rename(tmp, real_backup)
        if not make_dir_link(tmp, outside):
            os.rename(real_backup, tmp)
            self.skipTest('directory links are not supported on this host')
        self.assertTrue(tmp.is_junction() or tmp.is_symlink())

        await self.assert_all_routes_503(doc['id'])
        # The live ticket's routes refuse too, and nothing is written into the external dir.
        r = await self.put_part(upload_id, 1, b'def')
        self.assertEqual(r.status_code, 503, r.text)
        self.assertEqual(r.json()['detail'], MSG_STORAGE)
        r = await self.client.post(f'{SHARE}/uploads/{upload_id}/complete', content=b'')
        self.assertEqual(r.status_code, 503, r.text)
        self.assertEqual(r.json()['detail'], MSG_STORAGE)
        self.assertEqual(tree_snapshot(outside), outside_snapshot)
        self.assertEqual(tree_snapshot(real_backup), real_snapshot)

        remove_link(tmp)
        os.rename(real_backup, tmp)
        # Without restart the pending upload completes and stored resources stay usable.
        done = await self.client.post(f'{SHARE}/uploads/{upload_id}/complete', content=b'')
        self.assertEqual(done.status_code, 204, done.text)
        titles = {item['title'] for item in await self.items()}
        self.assertEqual(titles, {'Doc', 'Pending'})
        r = await self.client.get(f'{SHARE}/resources/{doc["id"]}/content')
        self.assertEqual(r.status_code, 200, r.text)
        self.assertEqual(r.content, doc_content)
        self.assertEqual(tree_snapshot(outside), outside_snapshot)

    # -- 4. a single stored .bin swapped for a link to an outside file ------------

    async def test_runtime_blob_link_refused_and_recovers_without_restart(self):
        content = b'# Blob link target content\n'
        doc = await self.publish(content, 'doc.md', 'Blob Link Doc')
        resources = self.root / 'resources'
        blob = resources / f'{doc["id"]}.bin'
        backup = self.base / 'original.bin'
        backup.write_bytes(blob.read_bytes())
        outside_dir = self.base / 'outside-file-target'
        outside_dir.mkdir()
        outside_file = outside_dir / 'outside.bin'
        # Same bytes as the published blob: following the link would wrongly return 200.
        outside_file.write_bytes(content)
        outside_snapshot = tree_snapshot(outside_dir)

        blob.unlink()
        if not make_file_link(blob, outside_file):
            self.assertTrue(make_dir_link(blob, outside_dir),
                            'neither file symlinks nor directory junctions are supported here')
        self.assertTrue(blob.is_symlink() or blob.is_junction())

        r = await self.client.get(f'{SHARE}/resources/{doc["id"]}/content')
        self.assertEqual(r.status_code, 503, r.text)
        self.assertEqual(r.json()['detail'], MSG_STORAGE)
        r = await self.client.delete(f'{SHARE}/resources/{doc["id"]}')
        self.assertEqual(r.status_code, 503, r.text)
        self.assertEqual(r.json()['detail'], MSG_STORAGE)
        # The external target was neither read into a response nor deleted or changed.
        self.assertEqual(tree_snapshot(outside_dir), outside_snapshot)
        # The resource stays listed and recoverable; unrelated publishes still work.
        self.assertEqual([i['id'] for i in await self.items()], [doc['id']])
        fresh_content = b'# Unrelated publish while blob is linked\n'
        fresh = await self.publish(fresh_content, 'fresh.md', 'Fresh While Linked')
        self.assertEqual({i['id'] for i in await self.items()}, {doc['id'], fresh['id']})

        remove_link(blob)
        shutil.move(str(backup), str(blob))
        r = await self.client.get(f'{SHARE}/resources/{doc["id"]}/content')
        self.assertEqual(r.status_code, 200, r.text)
        self.assertEqual(r.content, content)
        r = await self.client.delete(f'{SHARE}/resources/{doc["id"]}')
        self.assertEqual(r.status_code, 204, r.text)
        self.assertEqual([i['id'] for i in await self.items()], [fresh['id']])
        self.assertEqual(tree_snapshot(outside_dir), outside_snapshot)

    # -- 5. a single stored .json swapped for a link to an outside file -----------

    async def test_runtime_metadata_link_refused_on_withdraw_and_recovers(self):
        content = b'# Metadata link doc\n'
        doc = await self.publish(content, 'meta.md', 'Metadata Link Doc')
        resources = self.root / 'resources'
        metadata = resources / f'{doc["id"]}.json'
        backup = self.base / 'original.json'
        backup.write_bytes(metadata.read_bytes())
        outside_dir = self.base / 'outside-meta-target'
        outside_dir.mkdir()
        outside_file = outside_dir / 'outside.json'
        outside_file.write_bytes(metadata.read_bytes())
        outside_snapshot = tree_snapshot(outside_dir)

        metadata.unlink()
        if not make_file_link(metadata, outside_file):
            self.assertTrue(make_dir_link(metadata, outside_dir),
                            'neither file symlinks nor directory junctions are supported here')
        self.assertTrue(metadata.is_symlink() or metadata.is_junction())

        r = await self.client.delete(f'{SHARE}/resources/{doc["id"]}')
        self.assertEqual(r.status_code, 503, r.text)
        self.assertEqual(r.json()['detail'], MSG_STORAGE)
        # Download still works because only the blob is read; metadata target stays untouched.
        r = await self.client.get(f'{SHARE}/resources/{doc["id"]}/content')
        self.assertEqual(r.status_code, 200, r.text)
        self.assertEqual(r.content, content)
        self.assertEqual(tree_snapshot(outside_dir), outside_snapshot)
        self.assertEqual([i['id'] for i in await self.items()], [doc['id']])

        remove_link(metadata)
        shutil.move(str(backup), str(metadata))
        r = await self.client.delete(f'{SHARE}/resources/{doc["id"]}')
        self.assertEqual(r.status_code, 204, r.text)
        self.assertEqual(await self.items(), [])
        self.assertEqual((resources / f'{doc["id"]}.bin').exists(), False)
        self.assertEqual(tree_snapshot(outside_dir), outside_snapshot)

    # -- 6. a single upload part swapped for a link to an outside file ------------

    async def test_runtime_part_link_refused_and_recovers_without_restart(self):
        payload = b'abc'
        upload_id = await self.create_ticket(payload, 'part.txt', 'Part Link')
        r = await self.put_part(upload_id, 0, payload)
        self.assertEqual(r.status_code, 204, r.text)
        part_path = self.root / 'tmp' / upload_id / 'part-0'
        backup = self.base / 'original-part'
        backup.write_bytes(part_path.read_bytes())
        outside_dir = self.base / 'outside-part-target'
        outside_dir.mkdir()
        outside_file = outside_dir / 'part-0'
        outside_file.write_bytes(payload)
        outside_snapshot = tree_snapshot(outside_dir)

        part_path.unlink()
        if not make_file_link(part_path, outside_file):
            self.assertTrue(make_dir_link(part_path, outside_dir),
                            'neither file symlinks nor directory junctions are supported here')
        self.assertTrue(part_path.is_symlink() or part_path.is_junction())

        # Completing (assemble -> read_part) and the idempotent re-send (read_part) both refuse.
        r = await self.client.post(f'{SHARE}/uploads/{upload_id}/complete', content=b'')
        self.assertEqual(r.status_code, 503, r.text)
        self.assertEqual(r.json()['detail'], MSG_STORAGE)
        r = await self.put_part(upload_id, 0, payload)
        self.assertEqual(r.status_code, 503, r.text)
        self.assertEqual(r.json()['detail'], MSG_STORAGE)
        self.assertEqual(tree_snapshot(outside_dir), outside_snapshot)
        self.assertEqual(await self.items(), [])

        remove_link(part_path)
        shutil.move(str(backup), str(part_path))
        done = await self.client.post(f'{SHARE}/uploads/{upload_id}/complete', content=b'')
        self.assertEqual(done.status_code, 204, done.text)
        items = await self.items()
        self.assertEqual(len(items), 1)
        r = await self.client.get(f'{SHARE}/resources/{items[0]["id"]}/content')
        self.assertEqual(r.status_code, 200, r.text)
        self.assertEqual(r.content, payload)
        self.assertEqual(tree_snapshot(outside_dir), outside_snapshot)


if __name__ == '__main__':
    unittest.main()
