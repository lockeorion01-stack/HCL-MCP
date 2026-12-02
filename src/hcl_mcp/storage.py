from __future__ import annotations

import hashlib
import json
import os
import re
import sqlite3
import subprocess
from contextlib import closing, contextmanager
from datetime import UTC, datetime
from pathlib import Path
from uuid import uuid4

from cryptography.fernet import Fernet
from filelock import FileLock

from hcl_mcp.errors import DomainError


def now():
    return datetime.now(UTC).isoformat()


def uid(prefix):
    return f"{prefix}-{uuid4().hex}"


def canonical(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False)


def digest(value):
    return hashlib.sha256(canonical(value).encode()).hexdigest()


def redact(text):
    return re.sub(
        r"(?im)^.*\b(?:password|secret|community|preshared-key|private-key|authentication-key)\b.*$",
        "[REDACTED credential-bearing line]",
        text,
    )


def private_directory(path: Path):
    path.mkdir(parents=True, exist_ok=True)
    if os.name == "nt":
        # A SID, never a user-supplied account name, scopes inherited access.
        identity = subprocess.run(
            ["whoami", "/user", "/fo", "csv", "/nh"],
            capture_output=True,
            text=True,
            check=True,
            timeout=10,
        ).stdout
        sid = re.search(r"S-1-5-[0-9-]+", identity)
        if not sid:
            raise RuntimeError("Cannot determine Windows security identity")
        subprocess.run(
            [
                "icacls",
                str(path),
                "/inheritance:r",
                "/grant:r",
                f"*{sid.group()}:(OI)(CI)F",
                "*S-1-5-18:(OI)(CI)F",
            ],
            check=True,
            capture_output=True,
            timeout=10,
        )
    else:
        path.chmod(0o700)


class Store:
    def __init__(self, home: Path):
        self.home = home.resolve()
        self.home.mkdir(parents=True, exist_ok=True)
        self.db = self.home / "state.db"
        with self.connection() as db:
            db.executescript("""
                PRAGMA journal_mode=WAL;
                CREATE TABLE IF NOT EXISTS objects (
                  kind TEXT NOT NULL, id TEXT NOT NULL, lab_id TEXT,
                  body TEXT NOT NULL, created_at TEXT NOT NULL,
                  PRIMARY KEY(kind,id));
                CREATE INDEX IF NOT EXISTS object_lab ON objects(kind,lab_id);
                CREATE TABLE IF NOT EXISTS submissions (
                  lab_id TEXT NOT NULL, key TEXT NOT NULL, plan_hash TEXT NOT NULL,
                  job_id TEXT NOT NULL, PRIMARY KEY(lab_id,key));
            """)

    @contextmanager
    def connection(self):
        with closing(sqlite3.connect(self.db, timeout=15)) as db:
            db.execute("PRAGMA busy_timeout=15000")
            db.execute("PRAGMA synchronous=FULL")
            with db:
                yield db

    def put(self, kind, key, body, lab_id=None, *, replace=False):
        operation = "INSERT OR REPLACE" if replace else "INSERT"
        try:
            with self.connection() as db:
                db.execute(
                    f"{operation} INTO objects VALUES (?,?,?,?,?)",
                    (kind, key, lab_id, canonical(body), now()),
                )
        except sqlite3.IntegrityError as exc:
            raise DomainError("ALREADY_EXISTS", f"{kind} already exists: {key}") from exc

    def get(self, kind, key):
        with self.connection() as db:
            row = db.execute(
                "SELECT body FROM objects WHERE kind=? AND id=?", (kind, key)
            ).fetchone()
        if row is None:
            raise DomainError("NOT_FOUND", f"Unknown {kind}: {key}")
        return json.loads(row[0])

    def patch(self, kind, key, values):
        with self.connection() as db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute(
                "SELECT body FROM objects WHERE kind=? AND id=?", (kind, key)
            ).fetchone()
            if row is None:
                raise DomainError("NOT_FOUND", f"Unknown {kind}: {key}")
            body = json.loads(row[0])
            body.update(values)
            db.execute(
                "UPDATE objects SET body=? WHERE kind=? AND id=?", (canonical(body), kind, key)
            )
        return body

    def list(self, kind, lab_id=None, limit=25, offset=0):
        if not 1 <= limit <= 100 or not 0 <= offset <= 1_000_000:
            raise DomainError("INVALID_PAGE", "limit must be 1..100; offset 0..1000000")
        where, args = "kind=?", [kind]
        if lab_id is not None:
            where += " AND lab_id=?"
            args.append(lab_id)
        with self.connection() as db:
            total = db.execute(f"SELECT count(*) FROM objects WHERE {where}", args).fetchone()[0]
            rows = db.execute(
                f"SELECT body FROM objects WHERE {where} ORDER BY created_at,id LIMIT ? OFFSET ?",
                [*args, limit, offset],
            ).fetchall()
        return {
            "items": [json.loads(r[0]) for r in rows],
            "total": total,
            "next_offset": offset + limit if offset + limit < total else None,
        }

    def all(self, kind):
        offset = 0
        while True:
            page = self.list(kind, limit=100, offset=offset)
            yield from page["items"]
            if page["next_offset"] is None:
                break
            offset = page["next_offset"]


class Evidence:
    def __init__(self, store: Store):
        self.store = store
        self.root = store.home / "evidence"
        self.root.mkdir(exist_ok=True)
        keyfile = store.home / "evidence.key"
        with FileLock(str(store.home / "keys.lock"), timeout=10):
            if not keyfile.exists():
                keyfile.write_bytes(Fernet.generate_key())
                if os.name != "nt":
                    keyfile.chmod(0o600)
        self.fernet = Fernet(keyfile.read_bytes())

    def add(self, lab_id, kind, value):
        text = value if isinstance(value, str) else canonical(value)
        key = uid("ev")
        raw = text.encode()
        (self.root / f"{key}.bin").write_bytes(self.fernet.encrypt(raw))
        meta = {
            "id": key,
            "lab_id": lab_id,
            "kind": kind,
            "created_at": now(),
            "sha256": hashlib.sha256(raw).hexdigest(),
            "bytes": len(raw),
            "encrypted": True,
        }
        self.store.put("evidence", key, meta, lab_id)
        return key

    def read(self, key, offset=0, limit=12000):
        if not 0 <= offset <= 16_000_000 or not 1 <= limit <= 20000:
            raise DomainError("INVALID_PAGE", "Evidence page out of bounds")
        meta = self.store.get("evidence", key)
        raw = self.fernet.decrypt((self.root / f"{key}.bin").read_bytes())
        if hashlib.sha256(raw).hexdigest() != meta["sha256"]:
            raise DomainError("EVIDENCE_CORRUPT", "Evidence digest mismatch")
        text = redact(raw.decode())
        return {
            **meta,
            "content": text[offset : offset + limit],
            "redacted": True,
            "next_offset": offset + limit if offset + limit < len(text) else None,
        }
