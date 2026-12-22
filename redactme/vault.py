import json
from hashlib import sha256
import msvcrt
import os
from pathlib import Path
import secrets
from tempfile import NamedTemporaryFile
from time import sleep
import zlib

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.kdf.scrypt import Scrypt

from .model import WorkError, normalize
from .identifiers import IdentifierDraft, find_codes, replace_codes


MAGIC = b"REDACTME-VAULT\x01"
MAX_CASE_BYTES = 280_000_000


def local_home():
    return Path(os.environ.get("LOCALAPPDATA", Path.home() / "AppData" / "Local")) / "RedactMe"


def derive(password, salt):
    return Scrypt(salt=salt, length=32, n=2**16, r=8, p=1).derive(password.encode("utf-8"))


class Vault:
    def __init__(self, path, salt, key, data, previous=None):
        self.path = path
        self.salt = salt
        self.key = key
        self.assignments = data["assignments"]
        self.originals = data["originals"]
        self.name = data["name"]
        self.previous = previous
        self.case_state = data.get("case")

    @classmethod
    def create(cls, name, password):
        if len(password) < 12:
            raise WorkError("Bitte ein Tresorpasswort mit mindestens 12 Zeichen wählen.")
        folder = local_home() / "Tresore"
        folder.mkdir(parents=True, exist_ok=True)
        salt = secrets.token_bytes(16)
        path = folder / (secrets.token_hex(8) + ".redact")
        vault = cls(path, salt, derive(password, salt), {"name": name, "assignments": {}, "originals": {}})
        vault.save()
        return vault

    @classmethod
    def open(cls, path, password):
        try:
            if path.stat().st_size > MAX_CASE_BYTES:
                raise ValueError
            blob = path.read_bytes()
            if not blob.startswith(MAGIC) or len(blob) < len(MAGIC) + 44:
                raise ValueError
            header = blob[:len(MAGIC) + 16]
            salt = header[len(MAGIC):]
            nonce = blob[len(header):len(header) + 12]
            key = derive(password, salt)
            payload = AESGCM(key).decrypt(nonce, blob[len(header) + 12:], header)
            if payload.startswith(b"Z"):
                inflater = zlib.decompressobj()
                payload = inflater.decompress(payload[1:], MAX_CASE_BYTES + 1)
                if len(payload) > MAX_CASE_BYTES or not inflater.eof:
                    raise ValueError
            data = json.loads(payload)
            return cls(path, salt, key, data, sha256(blob).digest())
        except (InvalidTag, ValueError, OSError, KeyError, TypeError, zlib.error) as error:
            raise WorkError("Der Tresor lässt sich mit diesem Passwort nicht öffnen.") from error

    def identifier(self, category, value):
        key = category + "/" + normalize(value)
        if key not in self.assignments:
            prefix = category + "_"
            next_id = 1 + max((int(code[len(prefix):]) for code in self.originals if code.startswith(prefix)), default=0)
            identifier = f"{prefix}{next_id:03}"
            self.assignments[key] = identifier
            self.originals[identifier] = value
        return self.assignments[key]

    def link(self, category, alias, canonical):
        key = category + "/" + normalize(alias)
        existing = self.assignments.get(key)
        canonical_key = category + "/" + normalize(canonical)
        target = self.assignments.get(canonical_key)
        if existing and target and existing != target:
            raise WorkError("Beide Schreibweisen haben bereits verschiedene Kennungen. Frühere Exporte bleiben konsistent.")
        if existing:
            self.assignments[canonical_key] = existing
        else:
            self.assignments[key] = self.identifier(category, canonical)
        self.save()

    def restore(self, text):
        return replace_codes(text, find_codes(text, self.originals))

    def draft(self):
        return IdentifierDraft(self.assignments, self.originals, self.originals, self.assignments)

    def save_case(self, snapshot):
        previous = self.case_state
        self.case_state = snapshot
        try:
            self.save()
        except Exception:
            self.case_state = previous
            raise

    def commit(self, draft):
        old_assignments = self.assignments.copy()
        old_originals = self.originals.copy()
        for key in draft.used:
            code = draft.assignments[key]
            if (key in self.assignments and self.assignments[key] != code or
                    code in self.originals and self.originals[code] != draft.originals[code]):
                raise WorkError("Die Exportkennung widerspricht einer bereits gespeicherten Zuordnung.")
        try:
            for key in draft.used:
                code = draft.assignments[key]
                self.assignments[key] = code
                self.originals[code] = draft.originals[code]
            self.save()
        except Exception:
            self.assignments = old_assignments
            self.originals = old_originals
            raise

    def save(self):
        data = {"assignments": self.assignments, "originals": self.originals, "name": self.name}
        if self.case_state is not None:
            data["case"] = self.case_state
        header = MAGIC + self.salt
        nonce = secrets.token_bytes(12)
        payload = json.dumps(data, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
        if len(payload) > MAX_CASE_BYTES:
            raise WorkError("Der Fall ist für eine einzelne gespeicherte Fallakte zu gross.")
        if self.case_state is not None:
            payload = b"Z" + zlib.compress(payload, level=3)
        encrypted = AESGCM(self.key).encrypt(nonce, payload, header)
        blob = header + nonce + encrypted
        temporary = None
        try:
            with NamedTemporaryFile(dir=self.path.parent, delete=False) as stream:
                temporary = Path(stream.name)
                stream.write(blob)
                stream.flush()
                os.fsync(stream.fileno())
            with self.path.with_suffix(".lock").open("a+b") as lock:
                lock.seek(0)
                try:
                    msvcrt.locking(lock.fileno(), msvcrt.LK_NBLCK, 1)
                except OSError as error:
                    raise WorkError("Der Tresor wird gerade in einer anderen Sitzung gespeichert.") from error
                try:
                    delays = (0, 0.05, 0.15, 0.35)
                    for delay in delays:
                        if delay:
                            sleep(delay)
                        current = sha256(self.path.read_bytes()).digest() if self.path.exists() else None
                        if current != self.previous:
                            raise WorkError("Der Tresor wurde geändert. Bitte neu öffnen und den Export wiederholen.")
                        try:
                            os.replace(temporary, self.path)
                        except PermissionError as error:
                            if getattr(error, "winerror", None) not in (5, 32, 33) or delay == delays[-1]:
                                raise
                        else:
                            self.previous = sha256(blob).digest()
                            break
                finally:
                    msvcrt.locking(lock.fileno(), msvcrt.LK_UNLCK, 1)
        finally:
            if temporary:
                temporary.unlink(missing_ok=True)
