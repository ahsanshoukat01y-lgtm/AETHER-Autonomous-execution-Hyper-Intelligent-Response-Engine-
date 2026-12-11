"""
AETHER - Autonomous Execution & Hyper-Intelligent Response Engine
core.py — Central nervous system: config, memory, logging, orchestration

Author  : Senior Principal Software Architect
Version : 2.0.0
Python  : 3.12+
"""

from __future__ import annotations

import json
import logging
import os
import re
import sqlite3
import threading
import time
import uuid
from dataclasses import dataclass, field, asdict
from datetime import datetime
from pathlib import Path
from typing import Any, Callable, Optional

# ─────────────────────────────────────────────
#  GLOBAL CONFIGURATION
# ─────────────────────────────────────────────

APP_NAME        = "AETHER"
APP_VERSION = "2.1.0"
BASE_DIR        = Path(__file__).parent
# Optional overrides (used by the test-suite so tests never touch real user data).
# When the variables are not set, behaviour is exactly as before.
DATA_DIR        = Path(os.environ["AETHER_DATA_DIR"]) if os.environ.get("AETHER_DATA_DIR") else BASE_DIR / "data"
LOG_DIR         = Path(os.environ["AETHER_LOG_DIR"]) if os.environ.get("AETHER_LOG_DIR") else BASE_DIR / "logs"
MEMORY_DB       = DATA_DIR / "memory.db"
PREFS_FILE      = DATA_DIR / "preferences.json"

DATA_DIR.mkdir(parents=True, exist_ok=True)
LOG_DIR.mkdir(parents=True, exist_ok=True)

# ─────────────────────────────────────────────
#  LOGGING
# ─────────────────────────────────────────────

def _mask_secrets(msg: str) -> str:
    """Redact accidental API key patterns before writing logs."""
    msg = re.sub(r"\bsk-[A-Za-z0-9_-]{12,}", "sk-***REDACTED***", msg)
    msg = re.sub(r"\bAIza[0-9A-Za-z_-]{16,}", "AIza***REDACTED***", msg)
    return msg


class _SecretRedactingFilter(logging.Filter):
    def filter(self, record: logging.LogRecord) -> bool:
        if isinstance(record.msg, str):
            record.msg = _mask_secrets(record.msg)
        if record.args:
            try:
                record.args = tuple(
                    _mask_secrets(a) if isinstance(a, str) else a
                    for a in (record.args if isinstance(record.args, tuple) else (record.args,))
                )
            except Exception:
                pass
        return True


def _setup_logger() -> logging.Logger:
    logger = logging.getLogger(APP_NAME)
    logger.setLevel(logging.DEBUG)
    if logger.handlers:
        return logger
    fmt = logging.Formatter(
        "%(asctime)s [%(levelname)-8s] %(name)s › %(message)s",
        datefmt="%Y-%m-%d %H:%M:%S",
    )
    redactor = _SecretRedactingFilter()
    # File handler — full debug
    fh = logging.FileHandler(LOG_DIR / f"aether_{datetime.now():%Y%m%d}.log", encoding="utf-8")
    fh.setLevel(logging.DEBUG)
    fh.setFormatter(fmt)
    fh.addFilter(redactor)
    # Console handler — INFO+
    ch = logging.StreamHandler()
    ch.setLevel(logging.INFO)
    ch.setFormatter(fmt)
    ch.addFilter(redactor)
    logger.addHandler(fh)
    logger.addHandler(ch)
    return logger

log = _setup_logger()


# ─────────────────────────────────────────────
#  AI BRAIN MODES
# ─────────────────────────────────────────────

AI_MODES = ("auto", "online", "offline")     # the three user-selectable modes
AI_MODE_RULES_ONLY = "off"                   # no AI at all (--no-ai / AETHER_AI_MODE=off). Runtime only, never saved.


def normalize_ai_mode(value: object, default: str = "auto", allow_rules_only: bool = True) -> str:
    """
    Return a valid ai_mode. 'Auto', ' ONLINE ' -> 'auto', 'online'. Unknown values fall back to `default`
    (a typo must never leave the assistant in an undefined state). 'off' (rules only) is only accepted
    when allow_rules_only is True.
    """
    v = str(value or "").strip().lower()
    if v in AI_MODES:
        return v
    if allow_rules_only and v == AI_MODE_RULES_ONLY:
        return v
    return default


# ─────────────────────────────────────────────
#  CONFIGURATION DATACLASS
# ─────────────────────────────────────────────

@dataclass
class AetherConfig:
    """Runtime configuration — loaded from env / prefs file."""

    # API keys (read from environment variables — never hard-code)
    openai_api_key: str         = field(default_factory=lambda: os.getenv("OPENAI_API_KEY", ""))
    anthropic_api_key: str      = field(default_factory=lambda: os.getenv("ANTHROPIC_API_KEY", ""))
    deepseek_api_key: str       = field(default_factory=lambda: os.getenv("DEEPSEEK_API_KEY", ""))
    gemini_api_key: str        = field(default_factory=lambda: os.getenv("GEMINI_API_KEY", ""))

    # AI Model settings
    primary_model: str          = "claude-sonnet-4-20250514"       # Claude Sonnet 4
    fallback_model: str         = "gpt-4o"
    deepseek_model: str         = "deepseek-v4-flash"   # set AETHER_DEEPSEEK_MODEL to override
    # ai_mode: auto = cloud first, local AI as automatic backup | online = cloud only | offline = local AI only.
    #          (off = rules only: --no-ai / AETHER_AI_MODE=off; runtime only and never saved.)
    #          Saved in preferences.json so the GUI choice survives a restart; AETHER_AI_MODE in .env is the default.
    ai_mode: str                = "auto"
    temperature: float          = 0.7
    max_tokens: int             = 1024
    api_timeout: int            = 20          # seconds before ReadTimeoutError retry

    # Local AI (llama.cpp). Nothing here is machine-specific: empty paths mean "look in <project>/local_ai".
    local_engine: str           = "llama-server"   # engine adapter (see local_llm.py)
    local_ai_dir: str           = ""               # "" -> <project>/local_ai  (models/ and llama.cpp/ live below it)
    local_model_path: str       = ""               # exact .gguf file; "" -> auto-detect in <local_ai_dir>/models
    local_model_name: str       = ""               # preferred model: part of the file name, e.g. "qwen3-4b"
    local_engine_path: str      = ""               # exact llama-server(.exe); "" -> auto-detect
    local_server_url: str       = ""               # use an already-running OpenAI-compatible server instead of launching one
    local_context_size: int     = 8192             # tokens (KV-cache RAM grows with this)
    local_temperature: float    = 0.6
    local_max_tokens: int       = 512              # max tokens generated per reply
    local_timeout: int          = 180              # seconds allowed for ONE generation
    local_load_timeout: int     = 240              # seconds allowed for loading the model
    local_threads: int          = 0                # CPU threads; 0 = let llama.cpp decide
    local_extra_args: str       = ""               # extra llama-server flags, e.g. "--jinja"
    local_idle_unload_minutes: int = 0             # free the model's RAM after N idle minutes; 0 = keep loaded
    local_rules_first: bool     = True             # when the LOCAL brain answers, run clear rule-engine commands instantly

    # Voice settings
    tts_rate: int               = 185         # words per minute
    tts_volume: float           = 0.95
    tts_voice_index: int        = 0           # 0=first system voice
    tts_voice_gender: str       = "male"      # male | female
    stt_language: str           = "en-US"     # primary; fallback detection for Urdu
    stt_energy_threshold: int   = 300
    stt_pause_duration: float   = 0.8

    # Behaviour
    user_name: str              = "Sir"
    personality_mode: str       = "butler"    # butler | casual | formal
    self_correction_retries: int = 3
    memory_max_entries: int     = 2000

    # System search
    search_drives: list[str]    = field(default_factory=lambda: ["C:\\", "D:\\", "/home", "/"])

    # PC Health thresholds
    health_cpu_threshold: float  = 85.0
    health_ram_threshold: float  = 85.0
    health_disk_threshold: float = 90.0

    # Security & Ransomware & Auto-Lock (auto-lock OFF by default for user safety)
    security_auto_lock_enabled: bool = False
    security_sensitivity: str        = "medium"     # low | medium | high
    ransomware_watch_dirs: list[str] = field(default_factory=list)
    # Auto-Lock safety knobs (all user-controllable; auto-lock itself stays OFF by default)
    autolock_min_severity: str       = ""           # "" = derive from sensitivity | medium | high | critical
    autolock_grace_seconds: float    = 20.0         # warning period during which 'cancel lock' aborts it
    autolock_confirmations: int      = 2            # qualifying alerts needed within the confirm window
    autolock_cooldown_seconds: float = 300.0        # minimum gap between two automatic locks

    # Backup & Apps & ML
    backup_target_dir: str       = ""
    favorite_apps: list[str]     = field(default_factory=lambda: ["chrome", "vscode", "notepad", "calculator"])
    ml_confidence_threshold: float = 0.55

    # Fields that come from .env / environment only. They are never written to
    # preferences.json and never read back from it, so editing .env always works.
    _ENV_ONLY = frozenset({
        "openai_api_key", "anthropic_api_key", "deepseek_api_key", "gemini_api_key",
        "primary_model", "fallback_model", "deepseek_model",
        "temperature", "max_tokens", "api_timeout",
    })

    def save(self) -> None:
        prefs = {k: v for k, v in asdict(self).items() if k not in self._ENV_ONLY}
        if prefs.get("ai_mode") not in AI_MODES:
            # Runtime-only 'off' (--no-ai): never overwrite the mode the user chose earlier in the GUI.
            prefs.pop("ai_mode", None)
            try:
                saved = normalize_ai_mode(json.loads(PREFS_FILE.read_text(encoding="utf-8")).get("ai_mode"),
                                          default="", allow_rules_only=False)
                if saved:
                    prefs["ai_mode"] = saved
            except Exception:
                pass
        PREFS_FILE.write_text(json.dumps(prefs, indent=2, ensure_ascii=False), encoding="utf-8")
        log.debug("Preferences saved.")

    def set_ai_mode(self, mode: str, persist: bool = True) -> str:
        """
        Validate and set the AI mode (auto | online | offline); optionally save it. Raises ValueError for
        anything else — the GUI/brain must never end up with an undefined mode.
        """
        m = normalize_ai_mode(mode, default="", allow_rules_only=False)
        if not m:
            raise ValueError(f"Unknown AI mode '{mode}'. Choose one of: {', '.join(AI_MODES)}.")
        self.ai_mode = m
        if persist:
            self.save()
        return m

    @classmethod
    def load(cls) -> "AetherConfig":
        cfg = cls()

        # 1) Environment / .env (explicit — dataclass defaults can't be patched later)
        try:
            from env_loader import apply_env_overrides
            apply_env_overrides(cfg)
        except Exception as exc:
            log.warning(f"Could not apply environment overrides: {exc}")

        # 2) Saved user preferences (voice / behaviour only)
        if PREFS_FILE.exists():
            try:
                data = json.loads(PREFS_FILE.read_text(encoding="utf-8"))
                for k, v in data.items():
                    if k in cls._ENV_ONLY:
                        continue
                    if k == "ai_mode":                     # only the three real modes are ever honoured from the file
                        v = normalize_ai_mode(v, default="", allow_rules_only=False)
                        if not v:
                            continue
                    if hasattr(cfg, k):
                        setattr(cfg, k, v)
                log.debug("Preferences loaded from disk.")
            except Exception as exc:
                log.warning(f"Could not load preferences: {exc}")

        # 3) Never leave an invalid mode behind (e.g. a typo in AETHER_AI_MODE)
        bad = cfg.ai_mode
        cfg.ai_mode = normalize_ai_mode(cfg.ai_mode, default="auto", allow_rules_only=True)
        if cfg.ai_mode != str(bad).strip().lower():
            log.warning(f"Invalid AI mode '{bad}' ignored — using 'auto'.")
        return cfg


# ─────────────────────────────────────────────
#  MEMORY SYSTEM  (SQLite + JSON sidecar)
# ─────────────────────────────────────────────

class MemoryManager:
    """
    Long-term episodic memory backed by SQLite.
    Supports semantic search (keyword), entity recall, and preference storage.
    """

    _DDL = """
    CREATE TABLE IF NOT EXISTS episodes (
        id          TEXT PRIMARY KEY,
        timestamp   TEXT NOT NULL,
        role        TEXT NOT NULL,          -- 'user' | 'assistant' | 'system'
        content     TEXT NOT NULL,
        tags        TEXT DEFAULT '',        -- comma-separated keywords
        session_id  TEXT NOT NULL
    );
    CREATE TABLE IF NOT EXISTS entities (
        name        TEXT PRIMARY KEY,
        kind        TEXT NOT NULL,          -- person | place | preference | fact
        value       TEXT NOT NULL,
        updated_at  TEXT NOT NULL
    );
    CREATE TABLE IF NOT EXISTS tasks (
        id          TEXT PRIMARY KEY,
        description TEXT NOT NULL,
        status      TEXT DEFAULT 'pending', -- pending | done | failed
        created_at  TEXT NOT NULL,
        completed_at TEXT
    );
    CREATE TABLE IF NOT EXISTS notes (
        id          TEXT PRIMARY KEY,
        title       TEXT DEFAULT '',
        content     TEXT NOT NULL,
        tags        TEXT DEFAULT '',
        created_at  TEXT NOT NULL,
        updated_at  TEXT NOT NULL
    );
    CREATE TABLE IF NOT EXISTS reminders (
        id          TEXT PRIMARY KEY,
        description TEXT NOT NULL,
        remind_at   TEXT NOT NULL,
        status      TEXT DEFAULT 'pending', -- pending | triggered | dismissed
        created_at  TEXT NOT NULL
    );
    CREATE TABLE IF NOT EXISTS routines (
        name        TEXT PRIMARY KEY,
        steps_json  TEXT NOT NULL,
        created_at  TEXT NOT NULL
    );
    CREATE TABLE IF NOT EXISTS audit_logs (
        id          TEXT PRIMARY KEY,
        timestamp   TEXT NOT NULL,
        category    TEXT NOT NULL,
        action      TEXT NOT NULL,
        target      TEXT DEFAULT '',
        status      TEXT NOT NULL,
        details     TEXT DEFAULT ''
    );
    CREATE TABLE IF NOT EXISTS health_history (
        id          INTEGER PRIMARY KEY AUTOINCREMENT,
        timestamp   TEXT NOT NULL,
        cpu         REAL,
        ram         REAL,
        disk        REAL,
        battery     REAL
    );
    CREATE TABLE IF NOT EXISTS file_ops_history (
        id          INTEGER PRIMARY KEY AUTOINCREMENT,
        timestamp   TEXT NOT NULL,
        operation   TEXT NOT NULL,
        source      TEXT DEFAULT '',
        destination TEXT DEFAULT '',
        status      TEXT NOT NULL
    );
    CREATE INDEX IF NOT EXISTS idx_ep_session ON episodes(session_id);
    CREATE INDEX IF NOT EXISTS idx_ep_tags    ON episodes(tags);
    CREATE INDEX IF NOT EXISTS idx_audit_ts   ON audit_logs(timestamp);
    """

    def __init__(self, config: AetherConfig, db_path: Optional[Path] = None):
        self.cfg        = config
        self.session_id = str(uuid.uuid4())
        self._lock      = threading.Lock()
        self._db_path   = Path(db_path) if db_path else MEMORY_DB
        self._conn: Optional[sqlite3.Connection] = None
        self._closed = False
        self._init_db()

    @property
    def is_closed(self) -> bool:
        """True once close() has run; background threads must not query after this."""
        return self._closed

    def _init_db(self) -> None:
        self._db_path.parent.mkdir(parents=True, exist_ok=True)
        self._conn = sqlite3.connect(str(self._db_path), check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        self._conn.executescript(self._DDL)
        self._conn.commit()
        log.info("Memory subsystem initialised.")

    # ── Episodes ──────────────────────────────

    def record(self, role: str, content: str, tags: list[str] | None = None) -> str:
        ep_id = str(uuid.uuid4())
        ts    = datetime.now().isoformat()
        tag_str = ",".join(tags or self._auto_tag(content))
        with self._lock:
            self._conn.execute(
                "INSERT INTO episodes VALUES (?,?,?,?,?,?)",
                (ep_id, ts, role, content, tag_str, self.session_id),
            )
            self._conn.commit()
        self._prune_if_needed()
        return ep_id

    def recall(self, query: str, limit: int = 8) -> list[dict]:
        """Keyword-based recall from memory — good enough for local use."""
        keywords = [w.strip().lower() for w in query.split() if len(w) > 3]
        if not keywords:
            return []
        # Build LIKE clauses
        clauses = " OR ".join(["LOWER(content) LIKE ?" for _ in keywords])
        params  = [f"%{kw}%" for kw in keywords]
        with self._lock:
            rows = self._conn.execute(
                f"SELECT * FROM episodes WHERE {clauses} ORDER BY timestamp DESC LIMIT ?",
                params + [limit],
            ).fetchall()
        return [dict(r) for r in rows]

    def recent(self, n: int = 20, session_only: bool = True) -> list[dict]:
        cond   = "WHERE session_id = ?" if session_only else ""
        params = [self.session_id] if session_only else []
        with self._lock:
            rows = self._conn.execute(
                f"SELECT * FROM episodes {cond} ORDER BY timestamp DESC LIMIT ?",
                params + [n],
            ).fetchall()
        return [dict(r) for r in reversed(rows)]

    # ── Entities / Preferences ─────────────────

    def remember_entity(self, name: str, kind: str, value: str) -> None:
        ts = datetime.now().isoformat()
        with self._lock:
            self._conn.execute(
                "INSERT INTO entities VALUES (?,?,?,?) "
                "ON CONFLICT(name) DO UPDATE SET value=excluded.value, updated_at=excluded.updated_at",
                (name.lower(), kind, value, ts),
            )
            self._conn.commit()

    def recall_entity(self, name: str) -> Optional[dict]:
        with self._lock:
            row = self._conn.execute(
                "SELECT * FROM entities WHERE name = ?", (name.lower(),)
            ).fetchone()
        return dict(row) if row else None

    def search_entities(self, query: str, limit: int = 5) -> list[dict]:
        """Find stored facts whose name or value shares a keyword with the query."""
        stop = {"what", "when", "where", "which", "your", "that", "this", "tell", "about",
                "remember", "did", "does", "the", "is", "my", "me", "do", "you", "was", "are"}
        words = [w.lower() for w in re.findall(r"\w+", query) if len(w) > 2 and w.lower() not in stop]
        if not words:
            return []
        clauses = " OR ".join(["name LIKE ? OR LOWER(value) LIKE ?" for _ in words])
        params: list = []
        for w in words:
            params += [f"%{w}%", f"%{w}%"]
        with self._lock:
            rows = self._conn.execute(
                f"SELECT * FROM entities WHERE {clauses} ORDER BY updated_at DESC LIMIT ?",
                params + [limit],
            ).fetchall()
        return [dict(r) for r in rows]

    def list_entities(self, limit: int = 50) -> list[dict]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT * FROM entities ORDER BY updated_at DESC LIMIT ?", (limit,)
            ).fetchall()
        return [dict(r) for r in rows]

    # ── Tasks ─────────────────────────────────

    def add_task(self, description: str) -> str:
        task_id = str(uuid.uuid4())
        with self._lock:
            self._conn.execute(
                "INSERT INTO tasks VALUES (?,?,'pending',?,NULL)",
                (task_id, description, datetime.now().isoformat()),
            )
            self._conn.commit()
        return task_id

    def complete_task(self, task_id: str, status: str = "done") -> None:
        with self._lock:
            self._conn.execute(
                "UPDATE tasks SET status=?, completed_at=? WHERE id=?",
                (status, datetime.now().isoformat(), task_id),
            )
            self._conn.commit()

    def pending_tasks(self) -> list[dict]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT * FROM tasks WHERE status='pending' ORDER BY created_at"
            ).fetchall()
        return [dict(r) for r in rows]

    def complete_task_by_query(self, query: str) -> Optional[dict]:
        """Complete a pending task matching ID, 1-based index, or substring."""
        tasks = self.pending_tasks()
        if not tasks:
            return None
        q = (query or "").strip().lower()
        match = None
        if q.isdigit():
            idx = int(q) - 1
            if 0 <= idx < len(tasks):
                match = tasks[idx]
        if match is None:
            for t in tasks:
                if t["id"] == q or q in t["description"].lower():
                    match = t
                    break
        if match is not None:
            self.complete_task(match["id"], "done")
        return match

    # ── Notes ─────────────────────────────────

    def add_note(self, title: str, content: str, tags: list[str] | None = None) -> str:
        note_id = str(uuid.uuid4())
        now = datetime.now().isoformat()
        tag_str = ",".join(tags or self._auto_tag(content))
        with self._lock:
            self._conn.execute(
                "INSERT INTO notes VALUES (?,?,?,?,?,?)",
                (note_id, title.strip(), content.strip(), tag_str, now, now),
            )
            self._conn.commit()
        return note_id

    def list_notes(self, limit: int = 30) -> list[dict]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT * FROM notes ORDER BY updated_at DESC LIMIT ?", (limit,)
            ).fetchall()
        return [dict(r) for r in rows]

    def search_notes(self, query: str, limit: int = 10) -> list[dict]:
        q = f"%{(query or '').strip().lower()}%"
        with self._lock:
            rows = self._conn.execute(
                "SELECT * FROM notes WHERE LOWER(title) LIKE ? OR LOWER(content) LIKE ? "
                "ORDER BY updated_at DESC LIMIT ?",
                (q, q, limit),
            ).fetchall()
        return [dict(r) for r in rows]

    def delete_note(self, note_id_or_title: str) -> bool:
        q = (note_id_or_title or "").strip().lower()
        with self._lock:
            cur = self._conn.execute(
                "DELETE FROM notes WHERE id = ? OR LOWER(title) = ?", (q, q)
            )
            self._conn.commit()
            return cur.rowcount > 0

    # ── Reminders ─────────────────────────────

    def add_reminder(self, description: str, remind_at: str) -> str:
        rem_id = str(uuid.uuid4())
        now = datetime.now().isoformat()
        with self._lock:
            self._conn.execute(
                "INSERT INTO reminders VALUES (?,?,?,'pending',?)",
                (rem_id, description.strip(), remind_at.strip(), now),
            )
            self._conn.commit()
        return rem_id

    def pending_reminders(self) -> list[dict]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT * FROM reminders WHERE status='pending' ORDER BY remind_at"
            ).fetchall()
        return [dict(r) for r in rows]

    def complete_reminder(self, rem_id: str, status: str = "triggered") -> None:
        with self._lock:
            self._conn.execute(
                "UPDATE reminders SET status=? WHERE id=?", (status, rem_id)
            )
            self._conn.commit()

    # ── Routines ──────────────────────────────

    def save_routine(self, name: str, steps: list[str]) -> None:
        now = datetime.now().isoformat()
        with self._lock:
            self._conn.execute(
                "INSERT INTO routines VALUES (?,?,?) "
                "ON CONFLICT(name) DO UPDATE SET steps_json=excluded.steps_json",
                (name.strip().lower(), json.dumps(steps), now),
            )
            self._conn.commit()

    def get_routine(self, name: str) -> Optional[list[str]]:
        with self._lock:
            row = self._conn.execute(
                "SELECT steps_json FROM routines WHERE name=?", (name.strip().lower(),)
            ).fetchone()
        if not row:
            return None
        try:
            return json.loads(row["steps_json"])
        except Exception:
            return None

    def list_routines(self) -> list[dict]:
        with self._lock:
            rows = self._conn.execute("SELECT * FROM routines ORDER BY name").fetchall()
        out = []
        for r in rows:
            d = dict(r)
            try:
                d["steps"] = json.loads(d["steps_json"])
            except Exception:
                d["steps"] = []
            out.append(d)
        return out

    # ── Audit, Health & File History ──────────

    def log_audit(self, category: str, action: str, target: str = "",
                  status: str = "ok", details: str = "") -> str:
        aid = str(uuid.uuid4())
        ts = datetime.now().isoformat()
        with self._lock:
            self._conn.execute(
                "INSERT INTO audit_logs VALUES (?,?,?,?,?,?,?)",
                (aid, ts, category, action, target[:400], status, details[:800]),
            )
            self._conn.commit()
        return aid

    def get_audit_logs(self, category: Optional[str] = None, limit: int = 50) -> list[dict]:
        with self._lock:
            if category:
                rows = self._conn.execute(
                    "SELECT * FROM audit_logs WHERE category=? ORDER BY timestamp DESC LIMIT ?",
                    (category, limit),
                ).fetchall()
            else:
                rows = self._conn.execute(
                    "SELECT * FROM audit_logs ORDER BY timestamp DESC LIMIT ?", (limit,)
                ).fetchall()
        return [dict(r) for r in rows]

    def record_health(self, cpu: float, ram: float, disk: float, battery: Optional[float]) -> None:
        ts = datetime.now().isoformat()
        with self._lock:
            self._conn.execute(
                "INSERT INTO health_history (timestamp, cpu, ram, disk, battery) VALUES (?,?,?,?,?)",
                (ts, cpu, ram, disk, battery),
            )
            self._conn.execute(
                "DELETE FROM health_history WHERE id NOT IN "
                "(SELECT id FROM health_history ORDER BY id DESC LIMIT 500)"
            )
            self._conn.commit()

    def get_health_history(self, limit: int = 30) -> list[dict]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT * FROM health_history ORDER BY id DESC LIMIT ?", (limit,)
            ).fetchall()
        return [dict(r) for r in rows]

    def record_file_op(self, operation: str, source: str = "", destination: str = "",
                       status: str = "ok") -> None:
        ts = datetime.now().isoformat()
        with self._lock:
            self._conn.execute(
                "INSERT INTO file_ops_history (timestamp, operation, source, destination, status) "
                "VALUES (?,?,?,?,?)",
                (ts, operation, source[:400], destination[:400], status),
            )
            self._conn.commit()

    def get_file_ops(self, limit: int = 30) -> list[dict]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT * FROM file_ops_history ORDER BY id DESC LIMIT ?", (limit,)
            ).fetchall()
        return [dict(r) for r in rows]

    # ── Helpers ───────────────────────────────

    @staticmethod
    def _auto_tag(text: str) -> list[str]:
        stop = {"the","a","an","is","it","in","on","at","to","of","and","or","but","i","you","me"}
        return list({w.lower() for w in text.split() if len(w) > 3 and w.lower() not in stop})[:10]

    def _prune_if_needed(self) -> None:
        with self._lock:
            count = self._conn.execute("SELECT COUNT(*) FROM episodes").fetchone()[0]
            if count > self.cfg.memory_max_entries:
                excess = count - self.cfg.memory_max_entries
                self._conn.execute(
                    "DELETE FROM episodes WHERE id IN "
                    "(SELECT id FROM episodes ORDER BY timestamp ASC LIMIT ?)", (excess,)
                )
                self._conn.commit()

    def build_context_window(self, query: str, max_chars: int = 6000) -> str:
        """Return a condensed memory string to inject into LLM prompts."""
        recent  = self.recent(n=12)
        related = self.recall(query, limit=5)
        seen    = {r["id"] for r in recent}
        combined = recent + [r for r in related if r["id"] not in seen]
        lines = []
        total = 0
        for ep in combined:
            line = f"[{ep['role'].upper()}] {ep['content']}"
            total += len(line)
            if total > max_chars:
                break
            lines.append(line)
        return "\n".join(lines)

    def close(self) -> None:
        # Close under the lock so a background thread can never be mid-query on a
        # connection that is being closed (that can crash the interpreter).
        with self._lock:
            if self._conn and not self._closed:
                try:
                    self._conn.commit()
                except Exception:
                    pass
                self._conn.close()
            self._closed = True


# ─────────────────────────────────────────────
#  EVENT BUS  (lightweight pub/sub)
# ─────────────────────────────────────────────

class EventBus:
    """Thread-safe event bus for decoupled module communication."""

    def __init__(self):
        self._subscribers: dict[str, list[Callable]] = {}
        self._lock = threading.Lock()

    def subscribe(self, event: str, handler: Callable) -> None:
        with self._lock:
            self._subscribers.setdefault(event, []).append(handler)

    def unsubscribe(self, event: str, handler: Callable) -> None:
        with self._lock:
            if event in self._subscribers:
                self._subscribers[event] = [h for h in self._subscribers[event] if h != handler]

    def publish(self, event: str, data: Any = None) -> None:
        with self._lock:
            handlers = list(self._subscribers.get(event, []))
        for h in handlers:
            try:
                threading.Thread(target=h, args=(data,), daemon=True).start()
            except Exception as exc:
                log.error(f"EventBus handler error [{event}]: {exc}")


# Standard event names
class Events:
    LISTENING_START    = "listening:start"
    LISTENING_STOP     = "listening:stop"
    USER_SPEECH        = "user:speech"
    AETHER_THINKING    = "aether:thinking"
    AETHER_REPLY       = "aether:reply"
    AETHER_SPEAKING    = "aether:speaking"
    AETHER_DONE        = "aether:done"
    ACTION_STARTED     = "action:started"
    ACTION_COMPLETE    = "action:complete"
    ACTION_FAILED      = "action:failed"
    SYSTEM_ERROR       = "system:error"
    AI_STATUS          = "ai:status"      # {"ok": bool, "provider": str, "model": str, "error": str}
    HEALTH_ALERT       = "health:alert"
    SECURITY_ALERT     = "security:alert"
    RANSOMWARE_ALERT   = "ransomware:alert"
    BACKUP_COMPLETE    = "backup:complete"
    SHUTDOWN           = "system:shutdown"


# ─────────────────────────────────────────────
#  AETHER KERNEL  (singleton)
# ─────────────────────────────────────────────

class AetherKernel:
    """
    Top-level singleton that owns config, memory, and event bus.
    All modules receive a reference to this kernel.
    """

    _instance: Optional["AetherKernel"] = None

    def __new__(cls, *args, **kwargs):
        if cls._instance is None:
            cls._instance = super().__new__(cls)
        return cls._instance

    def __init__(self, db_path: Optional[Path] = None, config: Optional[AetherConfig] = None):
        if hasattr(self, "_initialised"):
            return
        log.info(f"Booting {APP_NAME} v{APP_VERSION}…")
        self.config  = config if config is not None else AetherConfig.load()
        self.memory  = MemoryManager(self.config, db_path=db_path)
        self.bus     = EventBus()
        self._initialised = True
        log.info("Kernel online.")

    @classmethod
    def reset_singleton(cls) -> None:
        """Reset singleton (primarily for isolated test runs)."""
        if cls._instance is not None:
            try:
                cls._instance.memory.close()
            except Exception:
                pass
        cls._instance = None

    # ── Graceful shutdown ──────────────────────

    def shutdown(self) -> None:
        log.info("Kernel shutdown initiated.")
        self.bus.publish(Events.SHUTDOWN)
        self.config.save()
        self.memory.close()
        log.info(f"{APP_NAME} terminated cleanly.")

    # ── Quick helpers ──────────────────────────

    @property
    def user(self) -> str:
        return self.config.user_name

    def greet(self) -> str:
        hour = datetime.now().hour
        period = "morning" if hour < 12 else "afternoon" if hour < 17 else "evening"
        pending = len(self.memory.pending_tasks())
        task_note = f" You have {pending} pending task{'s' if pending != 1 else ''}." if pending else ""
        return (
            f"Good {period}, {self.user}. AETHER online and fully operational.{task_note} "
            "What shall we accomplish today?"
        )


# ─────────────────────────────────────────────
#  RETRY DECORATOR  (handles ReadTimeoutError)
# ─────────────────────────────────────────────

def with_retry(max_attempts: int = 3, delay: float = 2.0, exceptions=(Exception,)):
    """Decorator: retry a function up to max_attempts times on specified exceptions."""
    def decorator(fn: Callable) -> Callable:
        def wrapper(*args, **kwargs):
            last_exc = None
            for attempt in range(1, max_attempts + 1):
                try:
                    return fn(*args, **kwargs)
                except exceptions as exc:
                    last_exc = exc
                    log.warning(f"[{fn.__name__}] attempt {attempt}/{max_attempts} failed: {exc}")
                    if attempt < max_attempts:
                        time.sleep(delay * attempt)
            raise last_exc  # re-raise after exhausting retries
        return wrapper
    return decorator


# ─────────────────────────────────────────────
#  MODULE SELF-TEST
# ─────────────────────────────────────────────

if __name__ == "__main__":
    kernel = AetherKernel()
    print(kernel.greet())
    kernel.memory.record("user", "Test entry from core self-test", tags=["test"])
    recall = kernel.memory.recall("test entry")
    print(f"Memory recall returned {len(recall)} result(s).")
    kernel.shutdown()