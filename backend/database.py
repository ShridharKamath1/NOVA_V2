"""SQLite persistence layer with parameterized queries, strict user scoping, and audit logging."""
import json
import os
import sqlite3
import threading
import time
from datetime import datetime
from pathlib import Path

import config
from security import (
    DUMMY_PASSWORD_HASH,
    generate_token,
    hash_password,
    hash_token,
    normalize_username,
    sanitize_text,
    validate_conversation_id,
    validate_password_policy,
    verify_password,
)

MAX_FAILED_LOGINS = 5
LOCKOUT_SECONDS = 900  # 15 minutes
MAX_FACTS_PER_USER = 200
MAX_NOTES_PER_USER = 500
MAX_TODOS_PER_USER = 500
MAX_CONVERSATIONS_PER_USER = 200
MAX_AUDIT_LOGS = 10000


class OwnershipError(Exception):
    """Raised when a user attempts to access a resource belonging to another user."""


class Database:
    def __init__(self, path=None):
        self.path = Path(path or config.DB_PATH)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self._init_schema()
        self._restrict_permissions()

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(str(self.path), timeout=10, check_same_thread=False)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA foreign_keys = ON")
        conn.execute("PRAGMA journal_mode = WAL")
        conn.execute("PRAGMA busy_timeout = 5000")
        conn.execute("PRAGMA secure_delete = ON")
        return conn

    def _restrict_permissions(self) -> None:
        try:
            if os.name != "nt":
                os.chmod(self.path, 0o600)
        except OSError:
            pass

    def _init_schema(self) -> None:
        with self._lock:
            conn = self._connect()
            try:
                conn.executescript(
                    """
                    CREATE TABLE IF NOT EXISTS users (
                        id INTEGER PRIMARY KEY AUTOINCREMENT,
                        username TEXT UNIQUE NOT NULL,
                        password_hash TEXT NOT NULL,
                        role TEXT NOT NULL CHECK(role IN ('user', 'admin')),
                        is_active INTEGER NOT NULL DEFAULT 1,
                        failed_logins INTEGER NOT NULL DEFAULT 0,
                        locked_until REAL NOT NULL DEFAULT 0,
                        created_at REAL NOT NULL
                    );

                    CREATE TABLE IF NOT EXISTS sessions (
                        token_hash TEXT PRIMARY KEY,
                        user_id INTEGER NOT NULL,
                        csrf_token TEXT NOT NULL,
                        created_at REAL NOT NULL,
                        expires_at REAL NOT NULL,
                        last_seen_at REAL NOT NULL,
                        ip TEXT NOT NULL DEFAULT '',
                        user_agent TEXT NOT NULL DEFAULT '',
                        FOREIGN KEY(user_id) REFERENCES users(id) ON DELETE CASCADE
                    );
                    CREATE INDEX IF NOT EXISTS idx_sessions_user ON sessions(user_id);
                    CREATE INDEX IF NOT EXISTS idx_sessions_expires ON sessions(expires_at);

                    CREATE TABLE IF NOT EXISTS conversations (
                        id TEXT PRIMARY KEY,
                        user_id INTEGER NOT NULL,
                        title TEXT NOT NULL,
                        persona TEXT NOT NULL DEFAULT 'friendly',
                        history_json TEXT NOT NULL DEFAULT '[]',
                        created_at REAL NOT NULL,
                        updated_at REAL NOT NULL,
                        FOREIGN KEY(user_id) REFERENCES users(id) ON DELETE CASCADE
                    );
                    CREATE INDEX IF NOT EXISTS idx_conversations_user ON conversations(user_id, updated_at DESC);

                    CREATE TABLE IF NOT EXISTS memory_facts (
                        id INTEGER PRIMARY KEY AUTOINCREMENT,
                        user_id INTEGER NOT NULL,
                        fact TEXT NOT NULL,
                        created_at REAL NOT NULL,
                        UNIQUE(user_id, fact),
                        FOREIGN KEY(user_id) REFERENCES users(id) ON DELETE CASCADE
                    );

                    CREATE TABLE IF NOT EXISTS notes (
                        id INTEGER PRIMARY KEY AUTOINCREMENT,
                        user_id INTEGER NOT NULL,
                        text TEXT NOT NULL,
                        time_label TEXT NOT NULL,
                        created_at REAL NOT NULL,
                        FOREIGN KEY(user_id) REFERENCES users(id) ON DELETE CASCADE
                    );

                    CREATE TABLE IF NOT EXISTS todos (
                        id INTEGER PRIMARY KEY AUTOINCREMENT,
                        user_id INTEGER NOT NULL,
                        text TEXT NOT NULL,
                        done INTEGER NOT NULL DEFAULT 0,
                        created_at REAL NOT NULL,
                        FOREIGN KEY(user_id) REFERENCES users(id) ON DELETE CASCADE
                    );

                    CREATE TABLE IF NOT EXISTS audit_logs (
                        id INTEGER PRIMARY KEY AUTOINCREMENT,
                        user_id INTEGER,
                        event TEXT NOT NULL,
                        ip TEXT NOT NULL DEFAULT '',
                        details TEXT NOT NULL DEFAULT '',
                        created_at REAL NOT NULL
                    );
                    CREATE INDEX IF NOT EXISTS idx_audit_created ON audit_logs(created_at DESC);
                    """
                )
                conn.commit()
            finally:
                conn.close()

    # ------------------------------------------------------------------ audit
    def log_event(self, event: str, user_id=None, ip: str = "", details: str = "") -> None:
        safe_event = sanitize_text(event, 80, allow_newlines=False)
        safe_ip = sanitize_text(ip, 64, allow_newlines=False)
        safe_details = sanitize_text(details, 300, allow_newlines=False)
        now = time.time()
        with self._lock:
            conn = self._connect()
            try:
                conn.execute(
                    "INSERT INTO audit_logs (user_id, event, ip, details, created_at) VALUES (?, ?, ?, ?, ?)",
                    (user_id, safe_event, safe_ip, safe_details, now),
                )
                conn.execute(
                    "DELETE FROM audit_logs WHERE id NOT IN (SELECT id FROM audit_logs ORDER BY id DESC LIMIT ?)",
                    (MAX_AUDIT_LOGS,),
                )
                conn.commit()
            finally:
                conn.close()

    def get_audit_logs(self, limit: int = 100):
        safe_limit = max(1, min(200, int(limit)))
        with self._lock:
            conn = self._connect()
            try:
                rows = conn.execute(
                    """
                    SELECT a.id, a.user_id, u.username, a.event, a.ip, a.details, a.created_at
                    FROM audit_logs a
                    LEFT JOIN users u ON u.id = a.user_id
                    ORDER BY a.id DESC
                    LIMIT ?
                    """,
                    (safe_limit,),
                ).fetchall()
                return [dict(r) for r in rows]
            finally:
                conn.close()

    # ------------------------------------------------------------------ users
    def count_users(self) -> int:
        with self._lock:
            conn = self._connect()
            try:
                return int(conn.execute("SELECT COUNT(*) FROM users").fetchone()[0])
            finally:
                conn.close()

    def create_user(self, username: str, password: str, role: str = "user"):
        norm_username = normalize_username(username)
        validate_password_policy(password)
        if role not in ("user", "admin"):
            raise ValueError("Invalid role.")
        pw_hash = hash_password(password)
        now = time.time()
        with self._lock:
            conn = self._connect()
            try:
                cur = conn.execute(
                    "INSERT INTO users (username, password_hash, role, is_active, created_at) VALUES (?, ?, ?, 1, ?)",
                    (norm_username, pw_hash, role, now),
                )
                conn.commit()
                return {"id": cur.lastrowid, "username": norm_username, "role": role, "is_active": True, "created_at": now}
            except sqlite3.IntegrityError:
                raise ValueError("Username is already taken.")
            finally:
                conn.close()

    def bootstrap_admin_from_env(self) -> None:
        if self.count_users() > 0:
            return
        if not config.ADMIN_USERNAME or not config.ADMIN_PASSWORD:
            return
        try:
            user = self.create_user(config.ADMIN_USERNAME, config.ADMIN_PASSWORD, role="admin")
            self.migrate_legacy_json(user["id"])
            self.log_event("admin_bootstrapped", user_id=user["id"], details="Created initial admin from environment")
        except ValueError:
            print("NOVA: ADMIN_USERNAME/ADMIN_PASSWORD did not meet security requirements; skipping bootstrap.")

    def create_initial_admin(self, username: str, password: str):
        """Atomically create the very first admin user only when the users table is empty."""
        norm_username = normalize_username(username)
        validate_password_policy(password)
        pw_hash = hash_password(password)
        now = time.time()
        with self._lock:
            conn = self._connect()
            try:
                conn.execute("BEGIN IMMEDIATE")
                count = int(conn.execute("SELECT COUNT(*) FROM users").fetchone()[0])
                if count > 0:
                    conn.rollback()
                    raise PermissionError("Initial setup has already been completed.")
                cur = conn.execute(
                    "INSERT INTO users (username, password_hash, role, is_active, created_at) VALUES (?, ?, 'admin', 1, ?)",
                    (norm_username, pw_hash, now),
                )
                conn.commit()
                user = {"id": cur.lastrowid, "username": norm_username, "role": "admin", "is_active": True, "created_at": now}
            except Exception:
                try:
                    conn.rollback()
                except Exception:
                    pass
                raise
            finally:
                conn.close()
        self.migrate_legacy_json(user["id"])
        return user

    def authenticate_user(self, username: str, password: str):
        """
        Verify credentials in constant time and enforce lockout.
        Returns (user_dict_or_None, error_code).
        error_code is None on success, 'locked' when account locked, or 'invalid'.
        """
        try:
            norm_username = normalize_username(username)
        except ValueError:
            verify_password(password or "", DUMMY_PASSWORD_HASH)
            return None, "invalid"

        now = time.time()
        with self._lock:
            conn = self._connect()
            try:
                row = conn.execute(
                    "SELECT id, username, password_hash, role, is_active, failed_logins, locked_until FROM users WHERE username = ?",
                    (norm_username,),
                ).fetchone()
                if not row:
                    verify_password(password or "", DUMMY_PASSWORD_HASH)
                    return None, "invalid"

                if not row["is_active"]:
                    verify_password(password or "", DUMMY_PASSWORD_HASH)
                    return None, "invalid"

                if row["locked_until"] and row["locked_until"] > now:
                    verify_password(password or "", DUMMY_PASSWORD_HASH)
                    return None, "locked"

                if not verify_password(password or "", row["password_hash"]):
                    fails = int(row["failed_logins"]) + 1
                    locked_until = (now + LOCKOUT_SECONDS) if fails >= MAX_FAILED_LOGINS else 0
                    conn.execute(
                        "UPDATE users SET failed_logins = ?, locked_until = ? WHERE id = ?",
                        (0 if locked_until else fails, locked_until, row["id"]),
                    )
                    conn.commit()
                    return None, "locked" if locked_until else "invalid"

                conn.execute(
                    "UPDATE users SET failed_logins = 0, locked_until = 0 WHERE id = ?",
                    (row["id"],),
                )
                conn.commit()
                return {
                    "id": row["id"],
                    "username": row["username"],
                    "role": row["role"],
                    "is_active": bool(row["is_active"]),
                }, None
            finally:
                conn.close()

    def change_password(self, user_id: int, current_password: str, new_password: str, keep_token_hash: str = "") -> bool:
        validate_password_policy(new_password)
        with self._lock:
            conn = self._connect()
            try:
                row = conn.execute("SELECT password_hash FROM users WHERE id = ?", (user_id,)).fetchone()
                if not row or not verify_password(current_password, row["password_hash"]):
                    return False
                new_hash = hash_password(new_password)
                conn.execute(
                    "UPDATE users SET password_hash = ?, failed_logins = 0, locked_until = 0 WHERE id = ?",
                    (new_hash, user_id),
                )
                if keep_token_hash:
                    conn.execute(
                        "DELETE FROM sessions WHERE user_id = ? AND token_hash != ?",
                        (user_id, keep_token_hash),
                    )
                else:
                    conn.execute("DELETE FROM sessions WHERE user_id = ?", (user_id,))
                conn.commit()
                return True
            finally:
                conn.close()

    def list_users(self):
        with self._lock:
            conn = self._connect()
            try:
                rows = conn.execute(
                    """
                    SELECT u.id, u.username, u.role, u.is_active, u.failed_logins, u.locked_until, u.created_at,
                           (SELECT COUNT(*) FROM conversations c WHERE c.user_id = u.id) AS conversation_count
                    FROM users u
                    ORDER BY u.id ASC
                    """
                ).fetchall()
                return [
                    {
                        "id": r["id"],
                        "username": r["username"],
                        "role": r["role"],
                        "is_active": bool(r["is_active"]),
                        "locked": bool(r["locked_until"] and r["locked_until"] > time.time()),
                        "conversation_count": int(r["conversation_count"]),
                        "created_at": r["created_at"],
                    }
                    for r in rows
                ]
            finally:
                conn.close()

    def delete_user(self, user_id: int) -> bool:
        with self._lock:
            conn = self._connect()
            try:
                cur = conn.execute("DELETE FROM users WHERE id = ?", (user_id,))
                conn.commit()
                return cur.rowcount > 0
            finally:
                conn.close()

    # ------------------------------------------------------------------ sessions
    def create_session(self, user_id: int, ip: str = "", user_agent: str = ""):
        raw_token = generate_token()
        token_hash = hash_token(raw_token)
        csrf_token = generate_token()
        now = time.time()
        expires_at = now + (config.SESSION_TTL_HOURS * 3600)
        safe_ip = sanitize_text(ip, 64, allow_newlines=False)
        safe_ua = sanitize_text(user_agent, 200, allow_newlines=False)
        with self._lock:
            conn = self._connect()
            try:
                conn.execute("DELETE FROM sessions WHERE expires_at <= ?", (now,))
                conn.execute(
                    """
                    INSERT INTO sessions (token_hash, user_id, csrf_token, created_at, expires_at, last_seen_at, ip, user_agent)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (token_hash, user_id, csrf_token, now, expires_at, now, safe_ip, safe_ua),
                )
                conn.commit()
            finally:
                conn.close()
        return raw_token, csrf_token, token_hash

    def get_session(self, raw_token: str):
        if not raw_token or not isinstance(raw_token, str) or len(raw_token) > 256:
            return None
        token_hash = hash_token(raw_token)
        now = time.time()
        with self._lock:
            conn = self._connect()
            try:
                row = conn.execute(
                    """
                    SELECT s.token_hash, s.csrf_token, s.expires_at,
                           u.id AS user_id, u.username, u.role, u.is_active
                    FROM sessions s
                    JOIN users u ON u.id = s.user_id
                    WHERE s.token_hash = ?
                    """,
                    (token_hash,),
                ).fetchone()
                if not row:
                    return None
                if row["expires_at"] <= now or not row["is_active"]:
                    conn.execute("DELETE FROM sessions WHERE token_hash = ?", (token_hash,))
                    conn.commit()
                    return None
                conn.execute("UPDATE sessions SET last_seen_at = ? WHERE token_hash = ?", (now, token_hash))
                conn.commit()
                return {
                    "token_hash": row["token_hash"],
                    "csrf_token": row["csrf_token"],
                    "expires_at": row["expires_at"],
                    "user": {
                        "id": row["user_id"],
                        "username": row["username"],
                        "role": row["role"],
                    },
                }
            finally:
                conn.close()

    def revoke_session(self, raw_token: str) -> None:
        if not raw_token:
            return
        token_hash = hash_token(raw_token)
        with self._lock:
            conn = self._connect()
            try:
                conn.execute("DELETE FROM sessions WHERE token_hash = ?", (token_hash,))
                conn.commit()
            finally:
                conn.close()

    def overview_stats(self):
        now = time.time()
        with self._lock:
            conn = self._connect()
            try:
                users = int(conn.execute("SELECT COUNT(*) FROM users").fetchone()[0])
                admins = int(conn.execute("SELECT COUNT(*) FROM users WHERE role = 'admin'").fetchone()[0])
                conversations = int(conn.execute("SELECT COUNT(*) FROM conversations").fetchone()[0])
                active_sessions = int(conn.execute("SELECT COUNT(*) FROM sessions WHERE expires_at > ?", (now,)).fetchone()[0])
                facts = int(conn.execute("SELECT COUNT(*) FROM memory_facts").fetchone()[0])
                return {
                    "users": users,
                    "admins": admins,
                    "conversations": conversations,
                    "active_sessions": active_sessions,
                    "memory_facts": facts,
                }
            finally:
                conn.close()

    # ------------------------------------------------------------------ conversations
    def _history_to_ui_messages(self, history: list) -> list:
        out = []
        for item in history:
            if not isinstance(item, dict):
                continue
            role = item.get("role")
            content = item.get("content")
            if role in ("user", "assistant") and isinstance(content, str) and content:
                out.append({"sender": role, "text": content})
        return out

    def list_conversations(self, user_id: int):
        with self._lock:
            conn = self._connect()
            try:
                rows = conn.execute(
                    """
                    SELECT id, title, persona, history_json, created_at, updated_at
                    FROM conversations
                    WHERE user_id = ?
                    ORDER BY updated_at DESC
                    """,
                    (user_id,),
                ).fetchall()
                result = []
                for r in rows:
                    try:
                        history = json.loads(r["history_json"])
                        if not isinstance(history, list):
                            history = []
                    except ValueError:
                        history = []
                    result.append({
                        "id": r["id"],
                        "title": r["title"],
                        "persona": r["persona"] if r["persona"] in config.PERSONAS else "friendly",
                        "messages": self._history_to_ui_messages(history),
                        "updatedAt": int(r["updated_at"] * 1000),
                    })
                return result
            finally:
                conn.close()

    def count_user_conversations(self, user_id: int) -> int:
        with self._lock:
            conn = self._connect()
            try:
                return int(conn.execute("SELECT COUNT(*) FROM conversations WHERE user_id = ?", (user_id,)).fetchone()[0])
            finally:
                conn.close()

    def get_conversation_for_user(self, user_id: int, conversation_id: str):
        cid = validate_conversation_id(conversation_id)
        with self._lock:
            conn = self._connect()
            try:
                row = conn.execute(
                    "SELECT id, user_id, title, persona, history_json, created_at, updated_at FROM conversations WHERE id = ?",
                    (cid,),
                ).fetchone()
                if not row:
                    return None
                if int(row["user_id"]) != int(user_id):
                    raise OwnershipError("Conversation belongs to another user.")
                try:
                    history = json.loads(row["history_json"])
                    if not isinstance(history, list):
                        history = []
                except ValueError:
                    history = []
                persona = row["persona"] if row["persona"] in config.PERSONAS else "friendly"
                return {
                    "id": row["id"],
                    "title": row["title"],
                    "persona": persona,
                    "history": history,
                    "created_at": row["created_at"],
                    "updated_at": row["updated_at"],
                }
            finally:
                conn.close()

    def save_conversation(self, user_id: int, conversation_id: str, persona: str, history: list, title: str = None) -> None:
        cid = validate_conversation_id(conversation_id)
        safe_persona = persona if persona in config.PERSONAS else "friendly"
        history_json = json.dumps(history[-100:], ensure_ascii=False)
        now = time.time()
        with self._lock:
            conn = self._connect()
            try:
                row = conn.execute("SELECT user_id, title FROM conversations WHERE id = ?", (cid,)).fetchone()
                if row:
                    if int(row["user_id"]) != int(user_id):
                        raise OwnershipError("Conversation belongs to another user.")
                    new_title = sanitize_text(title, 100, allow_newlines=False) if title else row["title"]
                    conn.execute(
                        "UPDATE conversations SET title = ?, persona = ?, history_json = ?, updated_at = ? WHERE id = ? AND user_id = ?",
                        (new_title or "New chat", safe_persona, history_json, now, cid, user_id),
                    )
                else:
                    count = int(conn.execute("SELECT COUNT(*) FROM conversations WHERE user_id = ?", (user_id,)).fetchone()[0])
                    if count >= MAX_CONVERSATIONS_PER_USER:
                        raise ValueError("Conversation limit reached. Please delete old conversations first.")
                    safe_title = sanitize_text(title or "New chat", 100, allow_newlines=False) or "New chat"
                    conn.execute(
                        """
                        INSERT INTO conversations (id, user_id, title, persona, history_json, created_at, updated_at)
                        VALUES (?, ?, ?, ?, ?, ?, ?)
                        """,
                        (cid, user_id, safe_title, safe_persona, history_json, now, now),
                    )
                conn.commit()
            finally:
                conn.close()

    def rename_conversation(self, user_id: int, conversation_id: str, title: str) -> bool:
        cid = validate_conversation_id(conversation_id)
        safe_title = sanitize_text(title, 100, allow_newlines=False)
        if not safe_title:
            raise ValueError("Conversation title cannot be empty.")
        now = time.time()
        with self._lock:
            conn = self._connect()
            try:
                cur = conn.execute(
                    "UPDATE conversations SET title = ?, updated_at = ? WHERE id = ? AND user_id = ?",
                    (safe_title, now, cid, user_id),
                )
                conn.commit()
                return cur.rowcount > 0
            finally:
                conn.close()

    def delete_conversation(self, user_id: int, conversation_id: str) -> bool:
        cid = validate_conversation_id(conversation_id)
        with self._lock:
            conn = self._connect()
            try:
                cur = conn.execute(
                    "DELETE FROM conversations WHERE id = ? AND user_id = ?",
                    (cid, user_id),
                )
                conn.commit()
                return cur.rowcount > 0
            finally:
                conn.close()

    # ------------------------------------------------------------------ legacy migration
    def migrate_legacy_json(self, admin_user_id: int) -> None:
        mem_file = self.path.parent / "memory.json"
        if mem_file.exists():
            try:
                raw = json.loads(mem_file.read_text(encoding="utf-8"))
                if isinstance(raw, dict):
                    um = UserMemory(self, admin_user_id)
                    for fact in raw.get("facts", []):
                        if isinstance(fact, str) and fact.strip():
                            um.remember(fact)
                    for note in raw.get("notes", []):
                        if isinstance(note, dict) and isinstance(note.get("text"), str):
                            um.add_note(note["text"])
                    for todo in raw.get("todos", []):
                        if isinstance(todo, dict) and isinstance(todo.get("text"), str):
                            um.todo_add(todo["text"])
                if mem_file.stat().st_size > 2:
                    mem_file.replace(mem_file.with_suffix(".json.migrated"))
            except (ValueError, OSError):
                pass

        conv_file = self.path.parent / "conversations.json"
        if conv_file.exists():
            try:
                raw = json.loads(conv_file.read_text(encoding="utf-8"))
                if isinstance(raw, dict) and raw:
                    for cid, entry in list(raw.items())[:MAX_CONVERSATIONS_PER_USER]:
                        if not isinstance(entry, dict):
                            continue
                        try:
                            validate_conversation_id(cid)
                        except ValueError:
                            continue
                        history = entry.get("history", [])
                        if not isinstance(history, list):
                            history = []
                        persona = entry.get("persona", "friendly")
                        first_user = next(
                            (m.get("content", "") for m in history if isinstance(m, dict) and m.get("role") == "user" and isinstance(m.get("content"), str)),
                            "Imported chat",
                        )
                        title = first_user[:35] + ("..." if len(first_user) > 35 else "")
                        self.save_conversation(admin_user_id, cid, persona, history, title=title)
                    conv_file.replace(conv_file.with_suffix(".json.migrated"))
            except (ValueError, OSError):
                pass


class UserMemory:
    """SQLite-backed memory strictly scoped to a single authenticated user_id."""

    def __init__(self, db: Database, user_id: int):
        self.db = db
        self.user_id = int(user_id)

    @property
    def facts(self):
        with self.db._lock:
            conn = self.db._connect()
            try:
                rows = conn.execute(
                    "SELECT fact FROM memory_facts WHERE user_id = ? ORDER BY id ASC",
                    (self.user_id,),
                ).fetchall()
                return [r["fact"] for r in rows]
            finally:
                conn.close()

    def list_facts_with_ids(self):
        with self.db._lock:
            conn = self.db._connect()
            try:
                rows = conn.execute(
                    "SELECT id, fact, created_at FROM memory_facts WHERE user_id = ? ORDER BY id ASC",
                    (self.user_id,),
                ).fetchall()
                return [dict(r) for r in rows]
            finally:
                conn.close()

    def delete_fact_by_id(self, fact_id: int) -> bool:
        with self.db._lock:
            conn = self.db._connect()
            try:
                cur = conn.execute(
                    "DELETE FROM memory_facts WHERE id = ? AND user_id = ?",
                    (int(fact_id), self.user_id),
                )
                conn.commit()
                return cur.rowcount > 0
            finally:
                conn.close()

    def remember(self, fact: str) -> None:
        clean = sanitize_text(fact, 500, allow_newlines=False)
        if not clean:
            return
        with self.db._lock:
            conn = self.db._connect()
            try:
                count = int(conn.execute("SELECT COUNT(*) FROM memory_facts WHERE user_id = ?", (self.user_id,)).fetchone()[0])
                if count >= MAX_FACTS_PER_USER:
                    raise ValueError("Memory limit reached.")
                conn.execute(
                    "INSERT OR IGNORE INTO memory_facts (user_id, fact, created_at) VALUES (?, ?, ?)",
                    (self.user_id, clean, time.time()),
                )
                conn.commit()
            finally:
                conn.close()

    def forget(self, keyword: str) -> int:
        clean = sanitize_text(keyword, 100, allow_newlines=False).lower()
        if not clean:
            return 0
        with self.db._lock:
            conn = self.db._connect()
            try:
                rows = conn.execute(
                    "SELECT id, fact FROM memory_facts WHERE user_id = ?",
                    (self.user_id,),
                ).fetchall()
                to_delete = [(r["id"],) for r in rows if clean in r["fact"].lower()]
                if to_delete:
                    conn.executemany("DELETE FROM memory_facts WHERE id = ? AND user_id = ?", [(i[0], self.user_id) for i in to_delete])
                    conn.commit()
                return len(to_delete)
            finally:
                conn.close()

    def add_note(self, text: str) -> None:
        clean = sanitize_text(text, 1000, allow_newlines=True)
        if not clean:
            return
        with self.db._lock:
            conn = self.db._connect()
            try:
                count = int(conn.execute("SELECT COUNT(*) FROM notes WHERE user_id = ?", (self.user_id,)).fetchone()[0])
                if count >= MAX_NOTES_PER_USER:
                    raise ValueError("Notes limit reached.")
                conn.execute(
                    "INSERT INTO notes (user_id, text, time_label, created_at) VALUES (?, ?, ?, ?)",
                    (self.user_id, clean, datetime.now().isoformat(timespec="minutes"), time.time()),
                )
                conn.commit()
            finally:
                conn.close()

    def notes(self):
        with self.db._lock:
            conn = self.db._connect()
            try:
                rows = conn.execute(
                    "SELECT id, text, time_label FROM notes WHERE user_id = ? ORDER BY id ASC",
                    (self.user_id,),
                ).fetchall()
                return [{"id": r["id"], "text": r["text"], "time": r["time_label"]} for r in rows]
            finally:
                conn.close()

    def clear_notes(self) -> None:
        with self.db._lock:
            conn = self.db._connect()
            try:
                conn.execute("DELETE FROM notes WHERE user_id = ?", (self.user_id,))
                conn.commit()
            finally:
                conn.close()

    def todo_add(self, text: str) -> None:
        clean = sanitize_text(text, 500, allow_newlines=False)
        if not clean:
            return
        with self.db._lock:
            conn = self.db._connect()
            try:
                count = int(conn.execute("SELECT COUNT(*) FROM todos WHERE user_id = ?", (self.user_id,)).fetchone()[0])
                if count >= MAX_TODOS_PER_USER:
                    raise ValueError("To-do limit reached.")
                conn.execute(
                    "INSERT INTO todos (user_id, text, done, created_at) VALUES (?, ?, 0, ?)",
                    (self.user_id, clean, time.time()),
                )
                conn.commit()
            finally:
                conn.close()

    def todo_done(self, keyword: str):
        clean = sanitize_text(keyword, 100, allow_newlines=False).lower()
        if not clean:
            return None
        with self.db._lock:
            conn = self.db._connect()
            try:
                rows = conn.execute(
                    "SELECT id, text FROM todos WHERE user_id = ? AND done = 0 ORDER BY id ASC",
                    (self.user_id,),
                ).fetchall()
                for r in rows:
                    if clean in r["text"].lower():
                        conn.execute(
                            "UPDATE todos SET done = 1 WHERE id = ? AND user_id = ?",
                            (r["id"], self.user_id),
                        )
                        conn.commit()
                        return r["text"]
                return None
            finally:
                conn.close()

    def todos(self, include_done: bool = False):
        with self.db._lock:
            conn = self.db._connect()
            try:
                if include_done:
                    rows = conn.execute(
                        "SELECT id, text, done FROM todos WHERE user_id = ? ORDER BY id ASC",
                        (self.user_id,),
                    ).fetchall()
                else:
                    rows = conn.execute(
                        "SELECT id, text, done FROM todos WHERE user_id = ? AND done = 0 ORDER BY id ASC",
                        (self.user_id,),
                    ).fetchall()
                return [{"id": r["id"], "text": r["text"], "done": bool(r["done"])} for r in rows]
            finally:
                conn.close()

    def todo_clear_done(self) -> None:
        with self.db._lock:
            conn = self.db._connect()
            try:
                conn.execute("DELETE FROM todos WHERE user_id = ? AND done = 1", (self.user_id,))
                conn.commit()
            finally:
                conn.close()
