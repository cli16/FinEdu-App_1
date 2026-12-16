"""The bound admin account: a salted one-way password hash, never a reversible secret."""
import base64
import hashlib
import json
import os
import secrets
import tempfile
from pathlib import Path
from time import monotonic

USERNAME = 'admin'
ALGORITHM = 'pbkdf2_sha256'
ITERATIONS = 600_000
MIN_ITERATIONS = 100_000
MAX_ITERATIONS = 5_000_000
SALT_BYTES = 16
HASH_BYTES = 32
MIN_PASSWORD = 8
MAX_PASSWORD = 128
MAX_ACCOUNT_BYTES = 8_192
MAX_TOKENS = 8
MAX_FAILURES = 5
FAILURE_WINDOW = 60.0
SECRET_CONTEXT = b'finedu-secret-v1'


class AccountError(Exception):
    """Account problems; the API maps each one to a fixed client message."""


class AlreadyInitialized(AccountError):
    pass


class NotInitialized(AccountError):
    pass


class InvalidPassword(AccountError):
    pass


class Locked(AccountError):
    pass


class Unavailable(AccountError):
    pass


def parse_password(value: bytes) -> str | None:
    """Passwords arrive as UTF-16LE from the desktop SecureString; anything else is rejected."""
    try:
        text = value.decode('utf-16-le')
    except UnicodeDecodeError:
        return None
    if not MIN_PASSWORD <= len(text) <= MAX_PASSWORD:
        return None
    if any(ord(ch) < 32 or ord(ch) == 127 for ch in text):
        return None
    return text


def _derive(password: bytes, salt: bytes, iterations: int) -> bytes:
    return hashlib.pbkdf2_hmac('sha256', password, salt, iterations)


def derive_secret_entropy(password: bytes, salt: bytes) -> bytes:
    """Entropy for the account-bound DeepSeek key: same password, separate derivation context."""
    return hashlib.pbkdf2_hmac('sha256', password, salt + SECRET_CONTEXT, ITERATIONS, dklen=32)


def _encode(value: bytes) -> str:
    return base64.b64encode(value).decode('ascii')


def _decode(value: object, size: int) -> bytes:
    if not isinstance(value, str):
        raise ValueError('Account field must be text')
    raw = base64.b64decode(value, validate=True)
    if len(raw) != size:
        raise ValueError('Account field has the wrong length')
    return raw


class AccountStore:
    """One JSON file with the admin password hash, written atomically."""

    def __init__(self, path: Path | None = None):
        self.path = path or Path(os.environ['LOCALAPPDATA']) / 'FinEduApp' / 'account.json'

    def load(self) -> dict | None:
        try:
            if self.path.stat().st_size > MAX_ACCOUNT_BYTES:
                raise ValueError('Account file too large')
            raw = self.path.read_bytes()
        except FileNotFoundError:
            return None
        record = json.loads(raw)
        if (not isinstance(record, dict) or record.get('username') != USERNAME
                or record.get('algorithm') != ALGORITHM):
            raise ValueError('Unsupported account record')
        iterations = record.get('iterations')
        if type(iterations) is not int or not MIN_ITERATIONS <= iterations <= MAX_ITERATIONS:
            raise ValueError('Unsupported iteration count')
        return {'iterations': iterations,
                'salt': _decode(record.get('salt'), SALT_BYTES),
                'hash': _decode(record.get('hash'), HASH_BYTES)}

    def initialize(self, password: bytes) -> None:
        if self.path.exists():
            raise AlreadyInitialized(USERNAME)
        salt = secrets.token_bytes(SALT_BYTES)
        digest = _derive(password, salt, ITERATIONS)
        payload = json.dumps({
            'version': 1, 'username': USERNAME, 'algorithm': ALGORITHM, 'iterations': ITERATIONS,
            'salt': _encode(salt), 'hash': _encode(digest),
        }, separators=(',', ':')).encode()
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = None
        try:
            with tempfile.NamedTemporaryFile(dir=self.path.parent, delete=False) as f:
                tmp = Path(f.name)
                f.write(payload)
            try:
                # A hard link refuses to overwrite, so two instances cannot both bind the account.
                os.link(tmp, self.path)
            except FileExistsError:
                raise AlreadyInitialized(USERNAME) from None
            except OSError:
                os.replace(tmp, self.path)  # no hard links here: fall back to an atomic replace
        finally:
            if tmp is not None:
                tmp.unlink(missing_ok=True)

    def verify(self, record: dict, password: bytes) -> bool:
        return secrets.compare_digest(_derive(password, record['salt'], record['iterations']),
                                      record['hash'])


class Auth:
    """Account state, password checks and the bearer tokens of one backend process."""

    def __init__(self, store: AccountStore):
        self.store = store
        self.record: dict | None = None
        self.load_error = False
        self.tokens: dict[str, float] = {}
        self.failures: list[float] = []

    def load(self) -> None:
        try:
            self.record = self.store.load()
            self.load_error = False
        except (OSError, ValueError):
            self.record = None
            self.load_error = True

    @property
    def initialized(self) -> bool:
        return self.record is not None

    def state(self, token: bytes) -> dict:
        return {'initialized': self.initialized, 'authenticated': self.verify(token),
                'loadError': self.load_error}

    def verify(self, token: bytes) -> bool:
        return any(secrets.compare_digest(token, known.encode('utf-8')) for known in self.tokens)

    def setup(self, password: bytes) -> str:
        if self.load_error:
            raise Unavailable()
        if self.record is not None:
            raise AlreadyInitialized(USERNAME)
        try:
            self.store.initialize(password)
            self.record = self.store.load()
        except AlreadyInitialized:
            self.load()  # another process created the account first; adopt its record
            raise
        except (OSError, ValueError):
            raise Unavailable() from None
        if self.record is None:
            raise Unavailable()
        return self._issue()

    def login(self, password: bytes) -> str:
        if self.load_error:
            raise Unavailable()
        if self.record is None:
            raise NotInitialized()
        now = monotonic()
        self.failures = [seen for seen in self.failures if now - seen < FAILURE_WINDOW]
        if len(self.failures) >= MAX_FAILURES:
            raise Locked()
        if not self.store.verify(self.record, password):
            self.failures.append(now)
            raise InvalidPassword()
        self.failures.clear()
        return self._issue()

    def logout(self, token: bytes) -> None:
        for known in list(self.tokens):
            if secrets.compare_digest(token, known.encode('utf-8')):
                del self.tokens[known]

    def _issue(self) -> str:
        token = secrets.token_urlsafe(32)
        self.tokens[token] = monotonic()
        while len(self.tokens) > MAX_TOKENS:
            del self.tokens[min(self.tokens, key=self.tokens.get)]
        return token
