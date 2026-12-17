"""Sharing platform API v1, mounted on the local FastAPI app.

The desktop client talks only to the loopback routes registered here. Identity is taken from
the authenticated local account token (``auth.username``), never from request metadata.
"""
import asyncio
import base64
import binascii
import hashlib
import hmac
import io
import json
import re
import secrets
import time
import unicodedata
import zipfile
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Callable

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import JSONResponse, Response

# Validation limits from the API contract.
MAX_FILE_BYTES = 20_971_520
PART_SIZE = 192_000
MAX_JSON_BYTES = 200_000
MAX_RESPONSE_BYTES = 256 * 1024
MAX_TITLE_UNITS = 80
MAX_DESCRIPTION_UNITS = 500
MAX_FILENAME_UNITS = 180
MAX_QUERY_UNITS = 80
MAX_CURSOR_LENGTH = 512
MAX_LIST_LIMIT = 100
TICKET_TTL = 30 * 60.0
MAX_PENDING_UPLOADS = 32
MAX_PENDING_BYTES = 128 * 1024 * 1024

ID_PATTERN = re.compile(r'^[A-Za-z0-9_-]{1,80}$')
SHA256_PATTERN = re.compile(r'^[0-9a-fA-F]{64}$')
HASH_PATTERN = re.compile(r'^[0-9a-f]{64}$')
DOCUMENT_EXTENSIONS = ('.pdf', '.docx', '.pptx', '.xlsx', '.md', '.txt')
OFFICE_PARTS = {
    '.docx': 'word/document.xml',
    '.pptx': 'ppt/presentation.xml',
    '.xlsx': 'xl/workbook.xml',
}
RESERVED_NAMES = frozenset({
    'CON', 'PRN', 'AUX', 'NUL', 'CONIN$', 'CONOUT$',
    *(name + str(number) for name in ('COM', 'LPT') for number in range(0, 10)),
    'COM¹', 'COM²', 'COM³', 'LPT¹', 'LPT²', 'LPT³',
})
META_KEYS = frozenset({'kind', 'title', 'description', 'fileName', 'size', 'sha256'})
LOCAL_SPACE = 'local'

MSG_LOGIN = '请先登录。'
MSG_FORBIDDEN = '当前账户没有执行此操作的权限。'
MSG_NOT_FOUND = '资源不存在或已撤回。'
MSG_INVALID = '请检查资源信息或文件格式。'
MSG_CONFLICT = '资源已变化，请刷新后重试。'
MSG_UPLOAD_INCOMPLETE = '上传尚未完成，请重新开始。'
MSG_HASH = '文件校验未通过，请重新上传。'
MSG_TOO_LARGE = '请求大小无效。'
MSG_RATE = '请求频繁，请稍后再试。'


class _Invalid(ValueError):
    """A request failed contract validation."""


def _units(value: object) -> int:
    """Length in UTF-16 code units, as the contract counts string lengths."""
    if not isinstance(value, str):
        raise _Invalid()
    try:
        raw = value.encode('utf-16-le')
    except UnicodeEncodeError:
        raise _Invalid() from None
    return len(raw) // 2


def _session_digest(token: bytes) -> str:
    # The raw bearer/session token is never stored with an upload ticket.
    return hashlib.sha256(b'finedu-sharing-session-v1:' + token).hexdigest()


def _format_time(ns: int) -> str:
    seconds, remainder = divmod(ns, 1_000_000_000)
    value = datetime.fromtimestamp(seconds, tz=timezone.utc).replace(microsecond=remainder // 1000)
    return value.strftime('%Y-%m-%dT%H:%M:%S.%fZ')


def _extension(name: str) -> str | None:
    dot = name.rfind('.')
    if dot <= 0:
        return None
    return name[dot:].lower()


def _valid_file_name(name: object) -> bool:
    if not isinstance(name, str):
        return False
    try:
        units = _units(name)
    except _Invalid:
        return False
    if not 1 <= units <= MAX_FILENAME_UNITS:
        return False
    if name in ('.', '..') or name[-1] in ' .':
        return False
    # Path separators, Windows-invalid characters and control characters.
    if any(ch in '<>:"/\\|?*' for ch in name):
        return False
    if any(ord(ch) < 32 or ord(ch) == 127 for ch in name):
        return False
    if any(unicodedata.category(ch) == 'Cf' for ch in name):
        return False
    dot = name.rfind('.')
    if dot <= 0 or dot == len(name) - 1:
        return False
    base = name[:dot]
    # Windows checks device names before the first dot, ignoring trailing spaces.
    device = name.split('.', 1)[0].rstrip(' ').upper()
    if device in RESERVED_NAMES or not base.strip(' .'):
        return False
    return True


def _valid_kind_extension(kind: str, name: str) -> bool:
    extension = _extension(name)
    if extension is None:
        return False
    if kind == 'skill':
        return extension == '.md'
    return kind == 'document' and extension in DOCUMENT_EXTENSIONS


def _json_object_pairs(pairs: list[tuple[str, object]]) -> dict:
    result: dict = {}
    for key, value in pairs:
        if key in result:
            raise _Invalid()
        result[key] = value
    return result


def _reject_constant(_value: str):
    raise _Invalid()


def _parse_json(raw: bytes) -> object:
    try:
        text = raw.decode('utf-8')
    except UnicodeDecodeError:
        raise _Invalid() from None
    try:
        return json.loads(text, object_pairs_hook=_json_object_pairs, parse_constant=_reject_constant)
    except (json.JSONDecodeError, ValueError, TypeError, RecursionError):
        raise _Invalid() from None


def _validate_metadata(payload: object) -> dict:
    if not isinstance(payload, dict) or set(payload) != META_KEYS:
        raise _Invalid()
    kind = payload['kind']
    if kind not in ('document', 'skill'):
        raise _Invalid()
    title = payload['title']
    if not isinstance(title, str):
        raise _Invalid()
    title = title.strip()
    if not 1 <= _units(title) <= MAX_TITLE_UNITS:
        raise _Invalid()
    description = payload['description']
    if not isinstance(description, str) or not 0 <= _units(description) <= MAX_DESCRIPTION_UNITS:
        raise _Invalid()
    file_name = payload['fileName']
    if not _valid_file_name(file_name) or not _valid_kind_extension(kind, file_name):
        raise _Invalid()
    size = payload['size']
    if type(size) is not int or not 1 <= size <= MAX_FILE_BYTES:
        raise _Invalid()
    sha256 = payload['sha256']
    if not isinstance(sha256, str) or not SHA256_PATTERN.fullmatch(sha256):
        raise _Invalid()
    return {
        'kind': kind,
        'title': title,
        'description': description,
        'fileName': file_name,
        'size': size,
        'sha256': sha256.lower(),
    }


def _valid_text_bytes(data: bytes) -> bool:
    if b'\x00' in data:
        return False
    try:
        data.decode('utf-8-sig')
    except UnicodeDecodeError:
        return False
    return True


def _valid_pdf(data: bytes) -> bool:
    return data.startswith(b'%PDF-') and b'%%EOF' in data[-4096:]


def _valid_office(extension: str, data: bytes) -> bool:
    required = OFFICE_PARTS[extension]
    try:
        with zipfile.ZipFile(io.BytesIO(data)) as archive:
            entries = archive.infolist()
            if len(entries) > 4096:
                return False
            if sum(entry.file_size for entry in entries) > 256 * 1024 * 1024:
                return False
            names = set()
            for entry in entries:
                name = entry.filename
                if '\x00' in name or name.startswith('/') or '\\' in name:
                    return False
                if any(part == '..' for part in name.split('/')):
                    return False
                if entry.flag_bits & 0x1:
                    return False
                names.add(name)
            return '[Content_Types].xml' in names and required in names
    except (zipfile.BadZipFile, ValueError, OSError, EOFError, NotImplementedError):
        return False


def _valid_content(kind: str, file_name: str, data: bytes) -> bool:
    extension = _extension(file_name)
    if kind == 'skill':
        return extension == '.md' and _valid_text_bytes(data)
    if kind != 'document' or extension is None:
        return False
    if extension in ('.md', '.txt'):
        return _valid_text_bytes(data)
    if extension == '.pdf':
        return _valid_pdf(data)
    if extension in OFFICE_PARTS:
        return _valid_office(extension, data)
    return False


@dataclass
class _UploadTicket:
    upload_id: str
    space: str
    owner: str
    role: str
    token_digest: str
    kind: str
    title: str
    description: str
    file_name: str
    size: int
    sha256: str
    expires_at: float
    created_at: float
    parts: list[bytes] = field(default_factory=list)
    received: int = 0
    state: str = 'open'
    resource_id: str | None = None


@dataclass
class _Resource:
    id: str
    space: str
    owner: str
    role: str
    kind: str
    title: str
    description: str
    file_name: str
    size: int
    sha256: str
    created_ns: int
    created_at: str
    data: bytes


class SharingService:
    """In-process store for one backend run; pending uploads expire and are purged."""

    def __init__(self):
        self.lock = asyncio.Lock()
        self.uploads: dict[str, _UploadTicket] = {}
        self.resources: dict[str, _Resource] = {}
        self._cursor_key = secrets.token_bytes(32)
        self._last_ns = 0

    def cleanup(self, now: float | None = None) -> None:
        now = time.monotonic() if now is None else now
        for upload_id, ticket in list(self.uploads.items()):
            if ticket.expires_at <= now:
                del self.uploads[upload_id]

    async def revoke_session(self, token: bytes) -> None:
        digest = _session_digest(token)
        async with self.lock:
            for upload_id, ticket in list(self.uploads.items()):
                if ticket.token_digest == digest:
                    del self.uploads[upload_id]

    def next_ns(self) -> int:
        now = time.time_ns()
        if now <= self._last_ns:
            now = self._last_ns + 1
        self._last_ns = now
        return now

    def _b64(self, raw: bytes) -> str:
        return base64.urlsafe_b64encode(raw).rstrip(b'=').decode('ascii')

    def _unb64(self, raw: str) -> bytes:
        if not raw or not re.fullmatch(r'[A-Za-z0-9_-]+', raw):
            raise _Invalid()
        try:
            return base64.urlsafe_b64decode(raw + '=' * (-len(raw) % 4))
        except (ValueError, binascii.Error):
            raise _Invalid() from None

    def make_cursor(self, resource: _Resource, user: str, kind: str | None,
                    query: str, mine: bool) -> str:
        filters = json.dumps([kind, query, mine], ensure_ascii=False,
                             separators=(',', ':')).encode('utf-8')
        payload = {
            'v': 1,
            's': [resource.space, user],
            'f': hashlib.sha256(filters).hexdigest(),
            'k': [resource.created_ns, resource.id],
        }
        raw = json.dumps(payload, ensure_ascii=False, separators=(',', ':')).encode('utf-8')
        signature = hmac.new(self._cursor_key, raw, hashlib.sha256).digest()[:16]
        return self._b64(raw) + '.' + self._b64(signature)

    def read_cursor(self, cursor: str, user: str, kind: str | None,
                    query: str, mine: bool) -> tuple[int, str]:
        if len(cursor) > MAX_CURSOR_LENGTH or '.' not in cursor:
            raise _Invalid()
        encoded, encoded_signature = cursor.split('.', 1)
        raw = self._unb64(encoded)
        signature = self._unb64(encoded_signature)
        expected = hmac.new(self._cursor_key, raw, hashlib.sha256).digest()[:16]
        if not hmac.compare_digest(signature, expected):
            raise _Invalid()
        try:
            payload = json.loads(raw.decode('utf-8'))
        except (UnicodeDecodeError, json.JSONDecodeError):
            raise _Invalid() from None
        if not isinstance(payload, dict) or set(payload) != {'v', 's', 'f', 'k'}:
            raise _Invalid()
        filters = json.dumps([kind, query, mine], ensure_ascii=False,
                             separators=(',', ':')).encode('utf-8')
        if (payload['v'] != 1 or payload['s'] != [LOCAL_SPACE, user]
                or payload['f'] != hashlib.sha256(filters).hexdigest()):
            raise _Invalid()
        key = payload['k']
        if (not isinstance(key, list) or len(key) != 2
                or type(key[0]) is not int or key[0] < 0
                or not isinstance(key[1], str) or not ID_PATTERN.fullmatch(key[1])):
            raise _Invalid()
        return key[0], key[1]


def _identity(auth, bearer: Callable[[Request], bytes], request: Request) -> tuple[str, str, str]:
    username = auth.username(bearer(request))
    if username not in ('teacher', 'student'):
        raise HTTPException(401, MSG_LOGIN)
    return LOCAL_SPACE, username, username


def _view(resource: _Resource, user: str) -> dict:
    return {
        'id': resource.id,
        'kind': resource.kind,
        'title': resource.title,
        'description': resource.description,
        'fileName': resource.file_name,
        'size': resource.size,
        'sha256': resource.sha256,
        'author': resource.owner,
        'role': resource.role,
        'createdAt': resource.created_at,
        'mine': resource.space == LOCAL_SPACE and resource.owner == user,
    }


def add_sharing_routes(api: FastAPI, auth, bearer: Callable[[Request], bytes],
                       service: SharingService) -> None:
    """Mount the six sharing routes on the local app."""

    @api.get('/sharing/v1/resources')
    async def list_resources(request: Request):
        space, user, _role = _identity(auth, bearer, request)
        query = request.query_params.get('q', '')
        try:
            if _units(query) > MAX_QUERY_UNITS:
                raise _Invalid()
        except _Invalid:
            raise HTTPException(422, MSG_INVALID) from None
        raw_kind = request.query_params.get('kind')
        if raw_kind:
            if raw_kind not in ('document', 'skill'):
                raise HTTPException(422, MSG_INVALID)
            kind: str | None = raw_kind
        else:
            kind = None
        raw_mine = request.query_params.get('mine', 'false')
        if raw_mine not in ('true', 'false'):
            raise HTTPException(422, MSG_INVALID)
        mine = raw_mine == 'true'
        raw_limit = request.query_params.get('limit', '20')
        if not re.fullmatch(r'[0-9]{1,3}', raw_limit):
            raise HTTPException(422, MSG_INVALID)
        limit = int(raw_limit)
        if not 1 <= limit <= MAX_LIST_LIMIT:
            raise HTTPException(422, MSG_INVALID)

        async with service.lock:
            service.cleanup()
            after: tuple[int, str] | None = None
            cursor = request.query_params.get('cursor', '')
            if cursor:
                try:
                    after = service.read_cursor(cursor, user, kind, query, mine)
                except _Invalid:
                    raise HTTPException(422, MSG_INVALID) from None
            needle = query.casefold()
            matches = [
                item for item in service.resources.values()
                if item.space == space
                and (kind is None or item.kind == kind)
                and (not mine or item.owner == user)
                and (not needle or needle in item.title.casefold()
                     or needle in item.description.casefold()
                     or needle in item.owner.casefold())
            ]
            matches.sort(key=lambda item: (item.created_ns, item.id), reverse=True)
            if after is not None:
                matches = [item for item in matches if (item.created_ns, item.id) < after]

            if not matches:
                body = json.dumps({'items': [], 'nextCursor': None},
                                  ensure_ascii=False, separators=(',', ':')).encode('utf-8')
                return Response(content=body, media_type='application/json')

            count = min(limit, len(matches))
            while True:
                page = matches[:count]
                more = len(matches) > count
                next_cursor = (service.make_cursor(page[-1], user, kind, query, mine)
                               if more else None)
                body = json.dumps(
                    {'items': [_view(item, user) for item in page], 'nextCursor': next_cursor},
                    ensure_ascii=False, separators=(',', ':')).encode('utf-8')
                if len(body) <= MAX_RESPONSE_BYTES or count <= 1:
                    break
                count -= 1
            return Response(content=body, media_type='application/json')

    @api.post('/sharing/v1/uploads', status_code=201)
    async def create_upload(request: Request):
        space, user, role = _identity(auth, bearer, request)
        media_type = request.headers.get('content-type', '').split(';', 1)[0].strip().lower()
        if media_type != 'application/json':
            raise HTTPException(422, MSG_INVALID)
        raw = await request.body()
        if len(raw) > MAX_JSON_BYTES:
            raise HTTPException(413, MSG_TOO_LARGE)
        try:
            meta = _validate_metadata(_parse_json(raw))
        except _Invalid:
            raise HTTPException(422, MSG_INVALID) from None
        token_digest = _session_digest(bearer(request))
        async with service.lock:
            service.cleanup()
            pending = [ticket for ticket in service.uploads.values()
                       if ticket.state == 'open' and ticket.space == space and ticket.owner == user]
            if (len(pending) >= MAX_PENDING_UPLOADS
                    or sum(ticket.size for ticket in pending) + meta['size'] > MAX_PENDING_BYTES):
                raise HTTPException(429, MSG_RATE)
            upload_id = 'up_' + secrets.token_hex(12)
            service.uploads[upload_id] = _UploadTicket(
                upload_id=upload_id, space=space, owner=user, role=role,
                token_digest=token_digest, kind=meta['kind'], title=meta['title'],
                description=meta['description'], file_name=meta['fileName'],
                size=meta['size'], sha256=meta['sha256'],
                expires_at=time.monotonic() + TICKET_TTL, created_at=time.monotonic())
        return JSONResponse({'uploadId': upload_id}, status_code=201)

    @api.post('/sharing/v1/uploads/{upload_id}/parts/{index}')
    async def upload_part(request: Request, upload_id: str, index: str):
        space, user, _role = _identity(auth, bearer, request)
        if not ID_PATTERN.fullmatch(upload_id):
            raise HTTPException(404, MSG_NOT_FOUND)
        if not re.fullmatch(r'(0|[1-9][0-9]{0,5})', index):
            raise HTTPException(422, MSG_INVALID)
        part_index = int(index)
        media_type = request.headers.get('content-type', '').split(';', 1)[0].strip().lower()
        if media_type != 'application/octet-stream':
            raise HTTPException(422, MSG_INVALID)
        raw = await request.body()
        if len(raw) > PART_SIZE:
            raise HTTPException(413, MSG_TOO_LARGE)
        token_digest = _session_digest(bearer(request))
        async with service.lock:
            service.cleanup()
            ticket = service.uploads.get(upload_id)
            if (ticket is None or ticket.space != space or ticket.owner != user
                    or not hmac.compare_digest(ticket.token_digest, token_digest)):
                raise HTTPException(404, MSG_NOT_FOUND)
            if ticket.state != 'open':
                raise HTTPException(409, MSG_CONFLICT)
            if part_index < len(ticket.parts):
                if ticket.parts[part_index] == raw:
                    return Response(status_code=204)
                raise HTTPException(409, MSG_CONFLICT)
            if part_index > len(ticket.parts):
                raise HTTPException(409, MSG_CONFLICT)
            remaining = ticket.size - ticket.received
            if remaining <= 0:
                raise HTTPException(409, MSG_CONFLICT)
            if len(raw) != min(PART_SIZE, remaining):
                raise HTTPException(422, MSG_INVALID)
            ticket.parts.append(raw)
            ticket.received += len(raw)
        return Response(status_code=204)

    @api.post('/sharing/v1/uploads/{upload_id}/complete')
    async def complete_upload(request: Request, upload_id: str):
        space, user, _role = _identity(auth, bearer, request)
        if not ID_PATTERN.fullmatch(upload_id):
            raise HTTPException(404, MSG_NOT_FOUND)
        if len(await request.body()) != 0:
            raise HTTPException(422, MSG_INVALID)
        token_digest = _session_digest(bearer(request))
        async with service.lock:
            service.cleanup()
            ticket = service.uploads.get(upload_id)
            if (ticket is None or ticket.space != space or ticket.owner != user
                    or not hmac.compare_digest(ticket.token_digest, token_digest)):
                raise HTTPException(404, MSG_NOT_FOUND)
            if ticket.state == 'completed':
                return Response(status_code=204)
            if ticket.state != 'open':
                raise HTTPException(409, MSG_CONFLICT)
            if ticket.received != ticket.size or sum(len(part) for part in ticket.parts) != ticket.size:
                raise HTTPException(409, MSG_UPLOAD_INCOMPLETE)
            data = b''.join(ticket.parts)
            if len(data) != ticket.size:
                ticket.state = 'failed'
                ticket.parts.clear()
                raise HTTPException(422, MSG_INVALID)
            actual = hashlib.sha256(data).hexdigest()
            if not hmac.compare_digest(actual, ticket.sha256):
                ticket.state = 'failed'
                ticket.parts.clear()
                raise HTTPException(422, MSG_HASH)
            if not _valid_content(ticket.kind, ticket.file_name, data):
                ticket.state = 'failed'
                ticket.parts.clear()
                raise HTTPException(422, MSG_INVALID)
            resource_id = 'res_' + secrets.token_hex(12)
            created_ns = service.next_ns()
            service.resources[resource_id] = _Resource(
                id=resource_id, space=ticket.space, owner=ticket.owner, role=ticket.role,
                kind=ticket.kind, title=ticket.title, description=ticket.description,
                file_name=ticket.file_name, size=ticket.size, sha256=ticket.sha256,
                created_ns=created_ns, created_at=_format_time(created_ns), data=data)
            ticket.state = 'completed'
            ticket.resource_id = resource_id
            ticket.parts.clear()
        return Response(status_code=204)

    @api.get('/sharing/v1/resources/{resource_id}/content')
    async def download_resource(request: Request, resource_id: str):
        space, _user, _role = _identity(auth, bearer, request)
        if not ID_PATTERN.fullmatch(resource_id):
            raise HTTPException(404, MSG_NOT_FOUND)
        async with service.lock:
            resource = service.resources.get(resource_id)
            if resource is None or resource.space != space:
                raise HTTPException(404, MSG_NOT_FOUND)
            data, size = resource.data, resource.size
        return Response(content=data, media_type='application/octet-stream',
                        headers={'Content-Length': str(size)})

    @api.delete('/sharing/v1/resources/{resource_id}')
    async def withdraw_resource(request: Request, resource_id: str):
        space, user, _role = _identity(auth, bearer, request)
        if not ID_PATTERN.fullmatch(resource_id):
            raise HTTPException(404, MSG_NOT_FOUND)
        async with service.lock:
            resource = service.resources.get(resource_id)
            if resource is None or resource.space != space:
                raise HTTPException(404, MSG_NOT_FOUND)
            if resource.owner != user:
                raise HTTPException(403, MSG_FORBIDDEN)
            del service.resources[resource_id]
            for upload_id, ticket in list(service.uploads.items()):
                if ticket.resource_id == resource_id:
                    del service.uploads[upload_id]
        return Response(status_code=204)
