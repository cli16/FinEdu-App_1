"""Two built-in demo accounts (teacher, student): salted password hashes, never reversible secrets."""
import base64
import hashlib
import json
import os
import secrets
import tempfile
from pathlib import Path
from time import monotonic

# Demo accounts: the password of each account is its own name. Only salted hashes are stored.
ACCOUNTS = ('teacher', 'student')
DEFAULT_PASSWORDS = {name: name for name in ACCOUNTS}
ALGORITHM = 'pbkdf2_sha256'
ITERATIONS = 600_000
MIN_ITERATIONS = 100_000
MAX_ITERATIONS = 5_000_000
SALT_BYTES = 16
HASH_BYTES = 32
MIN_PASSWORD = 1
MAX_PASSWORD = 128
MAX_ACCOUNT_BYTES = 8_192
MAX_TOKENS = 8
MAX_FAILURES = 5
FAILURE_WINDOW = 60.0
SECRET_CONTEXT = b'finedu-secret-v1'


class AccountError(Exception):
    """Account problems; the API maps each one to a fixed client message."""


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
    """One version-2 JSON file with the password hashes of both demo accounts, written atomically."""

    def __init__(self, path: Path | None = None):
        self.path = path or Path(os.environ['LOCALAPPDATA']) / 'FinEduApp' / 'account.json'

    def load(self) -> dict[str, dict] | None:
        """Returns the records keyed by account name; None when missing or legacy single-account."""
        try:
            if self.path.stat().st_size > MAX_ACCOUNT_BYTES:
                raise ValueError('Account file too large')
            raw = self.path.read_bytes()
        except FileNotFoundError:
            return None
        data = json.loads(raw)
        if not isinstance(data, dict):
            raise ValueError('Unsupported account file')
        # A version-1 file held only the old single admin account; it is replaced by the two
        # demo accounts on the next load instead of leaving the app unusable.
        if data.get('version') == 1 or 'username' in data:
            return None
        if data.get('version') != 2 or not isinstance(data.get('accounts'), list):
            raise ValueError('Unsupported account file')
        records: dict[str, dict] = {}
        for item in data['accounts']:
            if not isinstance(item, dict) or item.get('algorithm') != ALGORITHM:
                raise ValueError('Unsupported account record')
            name = item.get('username')
            if name not in ACCOUNTS or name in records:
                raise ValueError('Unsupported account record')
            iterations = item.get('iterations')
            if type(iterations) is not int or not MIN_ITERATIONS <= iterations <= MAX_ITERATIONS:
                raise ValueError('Unsupported iteration count')
            records[name] = {'iterations': iterations,
                             'salt': _decode(item.get('salt'), SALT_BYTES),
                             'hash': _decode(item.get('hash'), HASH_BYTES)}
        if set(records) != set(ACCOUNTS):
            raise ValueError('Account file is incomplete')
        return {name: records[name] for name in ACCOUNTS}

    def ensure(self) -> dict[str, dict]:
        """Loads the accounts, creating the two demo accounts when the file is missing or legacy."""
        current = self.load()
        if current is not None:
            return current
        legacy = self.path.exists()
        accounts = []
        for name in ACCOUNTS:
            salt = secrets.token_bytes(SALT_BYTES)
            digest = _derive(DEFAULT_PASSWORDS[name].encode('utf-8'), salt, ITERATIONS)
            accounts.append({'username': name, 'algorithm': ALGORITHM, 'iterations': ITERATIONS,
                             'salt': _encode(salt), 'hash': _encode(digest)})
        payload = json.dumps({'version': 2, 'accounts': accounts}, separators=(',', ':')).encode()
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = None
        try:
            with tempfile.NamedTemporaryFile(dir=self.path.parent, delete=False) as f:
                tmp = Path(f.name)
                f.write(payload)
            if legacy:
                # The old single-admin file cannot be used any more; replace it atomically.
                os.replace(tmp, self.path)
            else:
                try:
                    # A hard link refuses to overwrite, so two instances cannot both create the file.
                    os.link(tmp, self.path)
                except FileExistsError:
                    pass
                except OSError:
                    os.replace(tmp, self.path)  # no hard links here: fall back to an atomic replace
        finally:
            if tmp is not None:
                tmp.unlink(missing_ok=True)
        records = self.load()
        if records is None:
            raise Unavailable()
        return records

    def verify(self, record: dict, password: bytes) -> bool:
        return secrets.compare_digest(_derive(password, record['salt'], record['iterations']),
                                      record['hash'])


class Auth:
    """Account state, password checks and the bearer tokens of one backend process."""

    def __init__(self, store: AccountStore):
        self.store = store
        self.records: dict[str, dict] = {}
        self.load_error = False
        self.tokens: dict[str, tuple[str, float]] = {}
        self.failures: dict[str, list[float]] = {}

    def load(self) -> None:
        try:
            self.records = self.store.ensure()
            self.load_error = False
        except (OSError, ValueError, Unavailable):
            self.records = {}
            self.load_error = True

    @property
    def initialized(self) -> bool:
        return bool(self.records)

    @property
    def accounts(self) -> list[str]:
        return list(self.records)

    def state(self, token: bytes) -> dict:
        return {'initialized': self.initialized, 'authenticated': self.verify(token),
                'loadError': self.load_error, 'accounts': self.accounts}

    def verify(self, token: bytes) -> bool:
        return any(secrets.compare_digest(token, known.encode('utf-8')) for known in self.tokens)

    def username(self, token: bytes | str) -> str | None:
        if isinstance(token, str):
            token = token.encode('utf-8')
        for known, (username, _) in self.tokens.items():
            if secrets.compare_digest(token, known.encode('utf-8')):
                return username
        return None

    def login(self, username: str, password: bytes) -> str:
        if self.load_error:
            raise Unavailable()
        record = self.records.get(username)
        if record is None:
            raise InvalidPassword()
        now = monotonic()
        seen = [at for at in self.failures.get(username, []) if now - at < FAILURE_WINDOW]
        self.failures[username] = seen
        if len(seen) >= MAX_FAILURES:
            raise Locked()
        if not self.store.verify(record, password):
            seen.append(now)
            raise InvalidPassword()
        self.failures[username] = []
        return self._issue(username)

    def logout(self, token: bytes) -> None:
        for known in list(self.tokens):
            if secrets.compare_digest(token, known.encode('utf-8')):
                del self.tokens[known]

    def _issue(self, username: str) -> str:
        token = secrets.token_urlsafe(32)
        self.tokens[token] = (username, monotonic())
        while len(self.tokens) > MAX_TOKENS:
            del self.tokens[min(self.tokens, key=lambda known: self.tokens[known][1])]
        return token
