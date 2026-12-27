"""Persistent storage: remembered facts, notes, to-dos, and conversation transcripts."""

import json
import threading
from datetime import datetime

import config


class Memory:
    def __init__(self, path=None):
        self.path = path or config.DATA_DIR / "memory.json"
        self._lock = threading.Lock()
        self.data = {"facts": [], "notes": [], "todos": []}
        if self.path.exists():
            try:
                self.data.update(json.loads(self.path.read_text(encoding="utf-8")))
            except (ValueError, OSError):
                pass

    def _save(self):
        self.path.write_text(json.dumps(self.data, indent=2, ensure_ascii=False), encoding="utf-8")

    # ---- facts about the user (injected into the system prompt) ----
    @property
    def facts(self):
        return list(self.data["facts"])

    def remember(self, fact):
        with self._lock:
            if fact not in self.data["facts"]:
                self.data["facts"].append(fact)
                self._save()

    def forget(self, keyword):
        with self._lock:
            before = len(self.data["facts"])
            self.data["facts"] = [f for f in self.data["facts"] if keyword.lower() not in f.lower()]
            self._save()
            return before - len(self.data["facts"])

    # ---- notes ----
    def add_note(self, text):
        with self._lock:
            self.data["notes"].append({"text": text, "time": datetime.now().isoformat(timespec="minutes")})
            self._save()

    def notes(self):
        return list(self.data["notes"])

    def clear_notes(self):
        with self._lock:
            self.data["notes"] = []
            self._save()

    # ---- to-dos ----
    def todo_add(self, text):
        with self._lock:
            self.data["todos"].append({"text": text, "done": False})
            self._save()

    def todo_done(self, keyword):
        with self._lock:
            for t in self.data["todos"]:
                if not t["done"] and keyword.lower() in t["text"].lower():
                    t["done"] = True
                    self._save()
                    return t["text"]
        return None

    def todos(self, include_done=False):
        return [t for t in self.data["todos"] if include_done or not t["done"]]

    def todo_clear_done(self):
        with self._lock:
            self.data["todos"] = [t for t in self.data["todos"] if not t["done"]]
            self._save()


class TranscriptLogger:
    """Appends every exchange to ~/.nova/transcripts/YYYY-MM-DD.md"""

    def __init__(self):
        self.dir = config.DATA_DIR / "transcripts"
        self.dir.mkdir(exist_ok=True)

    def log(self, speaker, text):
        now = datetime.now()
        path = self.dir / f"{now:%Y-%m-%d}.md"
        with open(path, "a", encoding="utf-8") as f:
            f.write(f"**{now:%H:%M:%S} {speaker}:** {text}\n\n")
