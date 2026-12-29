"""Persistent file-backed memory (kept for offline smoke tests; API uses SQLite UserMemory)."""

import json
import os
import tempfile
import threading
from datetime import datetime
from pathlib import Path

import config
from security import sanitize_text

MAX_FACTS = 200
MAX_NOTES = 500
MAX_TODOS = 500


class Memory:
    def __init__(self, path=None):
        self.path = Path(path or config.DATA_DIR / "memory.json")
        self._lock = threading.Lock()
        self.data = {"facts": [], "notes": [], "todos": []}
        if self.path.exists():
            try:
                loaded = json.loads(self.path.read_text(encoding="utf-8"))
                if isinstance(loaded, dict):
                    for key in ("facts", "notes", "todos"):
                        if isinstance(loaded.get(key), list):
                            self.data[key] = loaded[key]
            except (ValueError, OSError):
                pass

    def _save(self):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        payload = json.dumps(self.data, indent=2, ensure_ascii=False)
        fd, tmp_path = tempfile.mkstemp(prefix=".memory-", suffix=".tmp", dir=str(self.path.parent))
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as fh:
                fh.write(payload)
            os.replace(tmp_path, self.path)
            if os.name != "nt":
                os.chmod(self.path, 0o600)
        except Exception:
            try:
                os.unlink(tmp_path)
            except OSError:
                pass
            raise

    # ---- facts about the user (injected into the system prompt) ----
    @property
    def facts(self):
        with self._lock:
            return list(self.data["facts"])

    def remember(self, fact):
        clean = sanitize_text(fact, 500, allow_newlines=False)
        if not clean:
            return
        with self._lock:
            if clean not in self.data["facts"]:
                if len(self.data["facts"]) >= MAX_FACTS:
                    raise ValueError("Memory limit reached.")
                self.data["facts"].append(clean)
                self._save()

    def forget(self, keyword):
        clean = sanitize_text(keyword, 100, allow_newlines=False).lower()
        if not clean:
            return 0
        with self._lock:
            before = len(self.data["facts"])
            self.data["facts"] = [f for f in self.data["facts"] if clean not in f.lower()]
            self._save()
            return before - len(self.data["facts"])

    # ---- notes ----
    def add_note(self, text):
        clean = sanitize_text(text, 1000, allow_newlines=True)
        if not clean:
            return
        with self._lock:
            if len(self.data["notes"]) >= MAX_NOTES:
                raise ValueError("Notes limit reached.")
            self.data["notes"].append({"text": clean, "time": datetime.now().isoformat(timespec="minutes")})
            self._save()

    def notes(self):
        with self._lock:
            return list(self.data["notes"])

    def clear_notes(self):
        with self._lock:
            self.data["notes"] = []
            self._save()

    # ---- to-dos ----
    def todo_add(self, text):
        clean = sanitize_text(text, 500, allow_newlines=False)
        if not clean:
            return
        with self._lock:
            if len(self.data["todos"]) >= MAX_TODOS:
                raise ValueError("To-do limit reached.")
            self.data["todos"].append({"text": clean, "done": False})
            self._save()

    def todo_done(self, keyword):
        clean = sanitize_text(keyword, 100, allow_newlines=False).lower()
        if not clean:
            return None
        with self._lock:
            for t in self.data["todos"]:
                if not t["done"] and clean in t["text"].lower():
                    t["done"] = True
                    self._save()
                    return t["text"]
        return None

    def todos(self, include_done=False):
        with self._lock:
            return [dict(t) for t in self.data["todos"] if include_done or not t["done"]]

    def todo_clear_done(self):
        with self._lock:
            self.data["todos"] = [t for t in self.data["todos"] if not t["done"]]
            self._save()


class TranscriptLogger:
    """Appends exchanges to ~/.nova/transcripts/YYYY-MM-DD.md with locking and sanitization."""

    def __init__(self):
        self.dir = config.DATA_DIR / "transcripts"
        self.dir.mkdir(exist_ok=True)
        self._lock = threading.Lock()

    def log(self, speaker, text):
        now = datetime.now()
        safe_speaker = sanitize_text(speaker, 40, allow_newlines=False) or "Unknown"
        safe_text = sanitize_text(text, 5000, allow_newlines=True)
        path = self.dir / f"{now:%Y-%m-%d}.md"
        with self._lock:
            with open(path, "a", encoding="utf-8") as f:
                f.write(f"**{now:%H:%M:%S} {safe_speaker}:** {safe_text}\n\n")
