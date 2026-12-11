"""
AETHER - Autonomous Execution & Hyper-Intelligent Response Engine
brain.py — LLM orchestration, intent classification, prompt engineering,
           multilingual detection, self-correction loop

Providers (tried in order, first success wins):
    1. the provider implied by AETHER_PRIMARY_MODEL   (claude-* | gpt-* | deepseek*)
    2. the provider implied by AETHER_FALLBACK_MODEL
    3. any other provider that has an API key configured

Author  : Senior Principal Software Architect
Version : 2.1.0
Python  : 3.10+
"""

from __future__ import annotations

import json
import re
import threading
import time
from dataclasses import dataclass
from datetime import datetime
from enum import Enum, auto
from pathlib import Path
from typing import Any, Optional

import requests  # pip install requests

from core import AI_MODES, AetherKernel, Events, log, normalize_ai_mode, with_retry
from command_registry import HELP_RULE, parse_help_request, render_help, spoken_summary
from local_llm import LocalLLMError, LocalLLMProvider, LocalLLMUnavailable

# ─────────────────────────────────────────────
#  INTENT TAXONOMY
# ─────────────────────────────────────────────

# ─────────────────────────────────────────────
#  AI-MODE REQUESTS ("ai status", "set ai mode to offline")
#  Recognised locally and strictly, so switching modes never depends on an AI being reachable.
# ─────────────────────────────────────────────

_MODE_WORD = r"(?P<m>auto|automatic|online|offline)"
_AI_STATUS_FORMS = [
    r"(?:show\s+(?:me\s+)?|what(?:'s|\s+is)\s+|tell\s+me\s+)?(?:the\s+|my\s+|current\s+)?ai(?:\s+brain)?\s+(?:status|mode)",
    r"(?:local|cloud)\s+ai\s+status",
    r"is\s+(?:the\s+)?local\s+ai\s+(?:ready|loaded|working|running)",
    r"which\s+ai\s+(?:am\s+i\s+using|are\s+you\s+using|is\s+active)",
]
_AI_SET_FORMS = [
    rf"(?:set|change|switch|put)\s+(?:the\s+)?ai(?:\s+brain)?(?:\s+mode)?\s+(?:to\s+)?{_MODE_WORD}(?:\s+mode)?(?:\s+karo)?",
    rf"(?:switch|go|change)\s+(?:to|into)\s+{_MODE_WORD}\s+(?:mode|ai)(?:\s+karo)?",
    rf"ai\s+mode\s*[:=]?\s*(?:to\s+)?{_MODE_WORD}(?:\s+karo)?",
    r"use\s+(?:the\s+)?(?:(?P<local>local)|(?P<cloud>cloud|online))\s+ai(?:\s+only)?",
]
_AI_STATUS_RES = [re.compile(rf"^{f}$", re.I) for f in _AI_STATUS_FORMS]
_AI_SET_RES = [re.compile(rf"^{f}$", re.I) for f in _AI_SET_FORMS]


def parse_ai_mode_request(text: str) -> Optional[tuple[str, Optional[str]]]:
    """('status', None) | ('set', 'auto'|'online'|'offline') | None. Whole-message matches only."""
    t = re.sub(r"[\s.!?,;:]+$", "", (text or "").strip().lower())
    t = re.sub(r"^(?:please|pls|can you|could you)\s+", "", t)
    t = re.sub(r"\s+", " ", t)
    if not t or len(t) > 70:
        return None
    for rx in _AI_SET_RES:
        m = rx.match(t)
        if m:
            gd = m.groupdict()
            if gd.get("local"):
                return ("set", "offline")
            if gd.get("cloud"):
                return ("set", "online")
            word = gd.get("m") or ""
            return ("set", "auto" if word.startswith("auto") else word)
    if any(rx.match(t) for rx in _AI_STATUS_RES):
        return ("status", None)
    return None


class _AiModeRule:
    """Duck-typed stand-in for a compiled regex in the rule table."""
    pattern = "<ai mode request — see parse_ai_mode_request>"

    @staticmethod
    def search(text: str):
        return True if parse_ai_mode_request(text) is not None else None


AI_MODE_RULE = _AiModeRule()


class Intent(Enum):
    # File / Folder
    OPEN_FILE           = auto()
    READ_FILE           = auto()
    FIND_FILE           = auto()
    DELETE_FILE         = auto()
    CREATE_FILE         = auto()
    LIST_DIR            = auto()
    COPY_FILE           = auto()
    MOVE_FILE           = auto()
    RENAME_FILE         = auto()
    ORGANIZE_FOLDER     = auto()
    FILE_HISTORY        = auto()
    # System & Apps
    OPEN_APP            = auto()
    SYSTEM_VOLUME       = auto()
    SYSTEM_SHUTDOWN     = auto()
    SYSTEM_RESTART      = auto()
    LIST_PROCESSES      = auto()
    KILL_PROCESS        = auto()
    PC_HEALTH           = auto()
    PC_HEALTH_HISTORY   = auto()
    SEARCH_APPS         = auto()
    APP_USAGE           = auto()
    STARTUP_APPS        = auto()
    FAVORITE_APPS       = auto()
    # Security / Ransomware / Auto-Lock / Permissions
    SECURITY_SCAN       = auto()
    RANSOMWARE_STATUS   = auto()
    RANSOMWARE_SIM      = auto()
    SECURITY_HISTORY    = auto()
    AUTO_LOCK_CONTROL   = auto()
    PERMISSIONS_STATUS  = auto()
    AUDIT_LOG           = auto()
    # Backup & Restore
    BACKUP_CREATE       = auto()
    BACKUP_LIST         = auto()
    BACKUP_VERIFY       = auto()
    BACKUP_RESTORE      = auto()
    # Storage Manager
    STORAGE_ANALYZE     = auto()
    LARGE_FILES         = auto()
    DUPLICATE_FILES     = auto()
    CLEANUP_PREVIEW     = auto()
    # Web / Search
    WEB_SEARCH          = auto()
    OPEN_URL            = auto()
    PLAY_MUSIC          = auto()
    # Memory / Productivity
    REMEMBER_FACT       = auto()
    RECALL_FACT         = auto()
    ADD_TASK            = auto()
    SHOW_TASKS          = auto()
    COMPLETE_TASK       = auto()
    ADD_NOTE            = auto()
    SHOW_NOTES          = auto()
    ADD_REMINDER        = auto()
    SHOW_REMINDERS      = auto()
    DAILY_SUMMARY       = auto()
    RUN_ROUTINE         = auto()
    # Coding Assistant
    CODING_EXPLAIN      = auto()
    CODING_REVIEW       = auto()
    CODING_PROJECT      = auto()
    CODING_ERROR        = auto()
    # Utilities / ML
    TELL_TIME           = auto()
    ML_STATUS           = auto()
    HELP                = auto()
    AI_MODE_CONTROL     = auto()
    # Conversation
    CHITCHAT            = auto()
    GREETING            = auto()
    FAREWELL            = auto()
    # Fallback
    UNKNOWN             = auto()


@dataclass
class ParsedIntent:
    intent: Intent
    confidence: float          # 0.0–1.0
    entities: dict[str, Any]   # extracted parameters
    raw_text: str
    language: str              # "en" | "ur" | "hi" | "mixed"
    requires_online: bool


# ─────────────────────────────────────────────
#  LANGUAGE DETECTOR
# ─────────────────────────────────────────────

URDU_MARKERS = {
    "کریں", "کرو", "ہے", "ہیں", "کیا", "مجھے", "آپ", "یہ",
    "وہ", "کھولو", "بند", "تلاش", "فائل", "فولڈر",
    # Romanised Urdu / Hinglish markers
    "karo", "kiya", "hai", "hain", "aap", "mujhe", "yeh", "woh",
    "kholo", "band", "talash", "shukriya", "theek", "chalao",
    "bata", "batao", "chalo", "abhi", "jaldi", "dhundo", "dhoondo",
    "meri", "mera", "mere", "kya", "kab", "kahan", "kaun",
}


def detect_language(text: str) -> str:
    lower = text.lower()
    tokens = set(re.findall(r"[a-z\u0600-\u06FF]+", lower))
    urdu_hit  = len(tokens & URDU_MARKERS)
    has_latin = bool(re.search(r"[a-z]", lower))
    has_urdu_script = bool(re.search(r"[\u0600-\u06FF]", text))

    if has_urdu_script and has_latin:
        return "mixed"
    if has_urdu_script:
        return "ur"
    if urdu_hit >= 1 and has_latin:
        return "mixed"   # Hinglish / Romanised Urdu
    return "en"


# ─────────────────────────────────────────────
#  RULE-BASED INTENT CLASSIFIER  (offline, fast)
# ─────────────────────────────────────────────
# Order matters: the first matching pattern wins.

_EXT = r"\w\.[A-Za-z0-9]{2,5}\b"          # something that looks like "notes.txt"

_INTENT_PATTERNS: list[tuple[re.Pattern, Intent, bool]] = [
    # (compiled regex, intent, requires_online)

    # ── Conversation anchors (must be the WHOLE message) ──
    (re.compile(r"^\W*(?:bye|goodbye|exit|quit|khuda hafiz|allah hafiz|alvida|band karo)\W*(?:aether)?\W*$", re.I),
        Intent.FAREWELL, False),
    (re.compile(r"^\W*(?:hello|hi|hey|salam|assalam(?:\s*o?\s*alaikum)?|good\s+(?:morning|afternoon|evening))\b"
                r"[\s,!.]*(?:aether)?[\s,!.]*(?:how are you|kaise ho|kya hal hai)?\W*$", re.I),
        Intent.GREETING, False),
    # "help", "show available commands", "what can you do"… (strict whole-message match; offline, see command_registry)
    (HELP_RULE, Intent.HELP, False),
    # "ai status", "set ai mode to offline"… (strict whole-message match; never needs the AI itself)
    (AI_MODE_RULE, Intent.AI_MODE_CONTROL, False),

    # ── Web ──
    (re.compile(r"\b(open|go to|visit|navigate to|navigate)\b.*(https?://|www\.|\b[\w-]+\.(?:com|org|net|io|pk|edu|gov|co)\b)", re.I),
        Intent.OPEN_URL, False),

    # ── Tasks & Productivity (before generic "create"/"show") ──
    (re.compile(r"\b(daily summary|productivity summary|aaj ki summary|summary dikhao)\b", re.I),
        Intent.DAILY_SUMMARY, False),
    (re.compile(r"\b(complete|finish|done|mark)\b.*\b(task|todo|to-do)\b", re.I),
        Intent.COMPLETE_TASK, False),
    (re.compile(r"\b(add|new|create|set|make)\b.*\b(task|todo|to-do)\b|\bnaya task\b", re.I),
        Intent.ADD_TASK, False),
    (re.compile(r"\b(show|list|what are|what's|kya|mere|my|pending)\b.*\b(tasks?|todos?|to-do)\b|^\W*(?:tasks?|todo|pending)\W*$", re.I),
        Intent.SHOW_TASKS, False),
    (re.compile(r"\b(add|set|create|remind)\b.*\b(reminder|remind me)\b|\bremind me\b", re.I),
        Intent.ADD_REMINDER, False),
    (re.compile(r"\b(show|list|my|pending)\b.*\breminders?\b", re.I),
        Intent.SHOW_REMINDERS, False),
    (re.compile(r"\b(add|save|create|new|write)\b.*\bnote\b", re.I),
        Intent.ADD_NOTE, False),
    (re.compile(r"\b(show|list|my|search)\b.*\bnotes?\b", re.I),
        Intent.SHOW_NOTES, False),
    (re.compile(r"\b(run|start)\b.*\broutine\b", re.I),
        Intent.RUN_ROUTINE, False),

    # ── Security, Ransomware, Auto-Lock & Permissions ──
    (re.compile(r"\b(ransomware)\b.*\b(simulat\w*|test\w*|demo)\b|\b(simulat\w*|test\w*)\b.*\bransomware\b", re.I),
        Intent.RANSOMWARE_SIM, False),
    (re.compile(r"\b(ransomware)\b.*\b(status|report|check|watch|monitor)\b", re.I),
        Intent.RANSOMWARE_STATUS, False),
    (re.compile(r"\b(security)\b.*\b(history|events|log|alerts)\b", re.I),
        Intent.SECURITY_HISTORY, False),
    (re.compile(r"\b(security|guard)\b.*\b(scan|check|status|report|karo)\b|\bscan\b.*\bsecurity\b", re.I),
        Intent.SECURITY_SCAN, False),
    (re.compile(r"\b(cancel|abort)\b.*\block\b|\bfalse alarm\b|\bauto[\s-]?lock\b", re.I),
        Intent.AUTO_LOCK_CONTROL, False),
    (re.compile(r"\b(audit\s+log|audit\s+trail)\b", re.I),
        Intent.AUDIT_LOG, False),
    (re.compile(r"\b(permissions?|protected\s+(?:folders?|directories|processes))\b", re.I),
        Intent.PERMISSIONS_STATUS, False),

    # ── Backup & Restore ──
    (re.compile(r"\b(restore|recover|roll\s*back|wapas)\b.*\bbackups?\b|\bbackups?\b.*\b(restore|recover|wapas)\b", re.I),
        Intent.BACKUP_RESTORE, False),
    (re.compile(r"\b(verify|check|test)\b.*\bbackups?\b", re.I),
        Intent.BACKUP_VERIFY, False),
    (re.compile(r"\b(list|show|my)\b.*\bbackups?\b", re.I),
        Intent.BACKUP_LIST, False),
    (re.compile(r"\b(restore|recover)\b.*\bbackup\b", re.I),
        Intent.BACKUP_RESTORE, False),
    (re.compile(r"\b(create|make|take|run|banao)\b.*\bbackup\b|\bbackup\b.*\b(folder|documents|desktop|downloads|karo|banao)\b", re.I),
        Intent.BACKUP_CREATE, False),

    # ── Storage Manager ──
    (re.compile(r"\b(large|big|heavy)\s+files?\b", re.I),
        Intent.LARGE_FILES, False),
    (re.compile(r"\bduplicate\s+files?\b|\bfind\s+duplicates?\b", re.I),
        Intent.DUPLICATE_FILES, False),
    (re.compile(r"\b(temp|temporary|cleanup|clean\s+up)\b.*\b(files?|preview|storage|space)\b", re.I),
        Intent.CLEANUP_PREVIEW, False),
    (re.compile(
        r"\b(storage|disk\s+space|disk\s+usage)\b.*\b(analy[sz]e|check|report|status|karo|dikhao)\b"
        r"|\bcheck\s+storage\b"
        # verb-first English phrasing ("analyze disk storage", "analyse my storage")
        r"|\b(analy[sz]e|analysis)\b.*\b(storage|disk|drive)s?\b"
        r"|\b(disk|drive)\s+storage\b"
        r"|\bstorage\s+(space|usage|analysis|status|report)\b"
        r"|\bhow\s+much\s+storage\b", re.I),
        Intent.STORAGE_ANALYZE, False),

    # ── Coding Assistant ──
    (re.compile(r"\b(explain|describe)\b.*\b(code|file|\.py)\b|\bcode\b.*\bexplain\b", re.I),
        Intent.CODING_EXPLAIN, False),
    (re.compile(r"\b(review|audit|improve|suggestions?)\b.*\bcode\b", re.I),
        Intent.CODING_REVIEW, False),
    (re.compile(r"\b(analy[sz]e|inspect|understand)\b.*\bproject\b", re.I),
        Intent.CODING_PROJECT, False),
    (re.compile(r"\b(analy[sz]e|debug|explain)\b.*\b(error|traceback|stack\s*trace)\b", re.I),
        Intent.CODING_ERROR, False),

    # ── Files (English + Urdu + Roman Urdu) ──
    (re.compile(r"\b(copy)\b.*\bto\b", re.I),
        Intent.COPY_FILE, False),
    (re.compile(r"\b(move)\b.*\bto\b", re.I),
        Intent.MOVE_FILE, False),
    (re.compile(r"\brename\b", re.I),
        Intent.RENAME_FILE, False),
    (re.compile(r"\borgani[sz]e\b.*\b(folder|directory|downloads|desktop|documents)\b", re.I),
        Intent.ORGANIZE_FOLDER, False),
    (re.compile(r"\b(file\s+(?:operation|search)\s+history|operation\s+history)\b", re.I),
        Intent.FILE_HISTORY, False),
    (re.compile(r"\b(find|search|locate|dhundo|dhoondo|talash)\b.*\b(files?|folders?|docs?|documents?|pdf|txt|jpg|png|py)\b"
                r"|\b[\w ._-]+\b.*\b(files?|folders?)\b.*\b(dhundo|dhoondo|talash(?:\s+karo)?)\b"
                r"|\b(find|locate|dhundo|dhoondo)\b\s+\S*" + _EXT
                + r"|^\s*.+?" + _EXT + r"\s+(?:dhundo|dhoondo|talash(?:\s+karo)?)\s*[.!?]*\s*$"
                + r"|\b(?:find|search(?:\s+for)?|locate)\b\s+[\w ._-]+[.!?]*$", re.I),
        Intent.FIND_FILE, False),
    (re.compile(r"\b(delete|remove|hata|hatao|mita|mitao)\b.*\b(file|folder)\b", re.I),
        Intent.DELETE_FILE, False),
    (re.compile(r"\b(create|make|new|banao)\b.*\b(file|folder|dir|directory)\b|\b(file|folder)\b.*\bbanao\b", re.I),
        Intent.CREATE_FILE, False),
    (re.compile(r"\bread\b.*\S+" + _EXT + r"|\b(read|show|display)\b.*\b(file|content|contents)\b|\b(file|document)\b.*\b(read|content|contents)\b|\b\S+" + _EXT + r"\s+(?:ka|ke)\s+(?:content|contents)\s+(?:read|parho|parh|dikhao|dikhaao)\b|\b(?:file|document)\s+\S+" + _EXT + r".*\b(?:parho|parh|read|dikhao|dikhaao)\b", re.I),
        Intent.READ_FILE, False),
    (re.compile(r"\b(list|show|display|dikhao|dikhaao)\b.*\b(files|folders|dir|directory|contents?)\b", re.I),
        Intent.LIST_DIR, False),

    # ── System & Apps ──
    (re.compile(r"\b(shutdown|shut down|power off|turn off)\b.*\b(computer|pc|system|laptop)\b"
                r"|\b(computer|pc|laptop)\b.*\b(shutdown|shut down|band karo)\b", re.I),
        Intent.SYSTEM_SHUTDOWN, False),
    (re.compile(r"\b(restart|reboot|dobara)\b.*\b(computer|pc|system|laptop)\b", re.I),
        Intent.SYSTEM_RESTART, False),
    (re.compile(r"\b(volume|sound|audio|awaaz|awaz)\b.*(up|down|mute|set|increase|decrease|louder|lower|kam|barha|barhao|badhao|\d+)"
                r"|(up|down|increase|decrease|raise|reduce|louder|lower|set)\b.*\b(volume|sound)\b|\b(mute|unmute)\b", re.I),
        Intent.SYSTEM_VOLUME, False),
    (re.compile(r"\b(health|status|performance)\b.*\b(history|log)\b", re.I),
        Intent.PC_HEALTH_HISTORY, False),
    (re.compile(r"\b(check|show|display|report|batao|dikhao|karo)\b.*\b(pc|computer|system|laptop)\b.*\b(health|status|performance)\b"
                r"|\b(pc|computer|system|laptop)\b.*\b(health|status|performance)\b.*\b(check|batao|dikhao|karo)\b"
                r"|\b(health|status|performance)\b.*\b(pc|computer|system|laptop)\b"
                r"|\b(cpu|ram|memory|battery|disk)\b.*\b(usage|status|health|space|batao|dikhao)\b", re.I),
        Intent.PC_HEALTH, False),
    (re.compile(r"\b(startup)\b.*\b(apps?|programs?)\b", re.I),
        Intent.STARTUP_APPS, False),
    (re.compile(r"\b(favou?rite)\b.*\b(apps?|applications?)\b", re.I),
        Intent.FAVORITE_APPS, False),
    (re.compile(r"\b(search|find|list)\b.*\binstalled\s+(?:apps?|applications?)\b|\bsearch\s+app\b", re.I),
        Intent.SEARCH_APPS, False),
    (re.compile(r"\b(app|application)\b.*\b(usage|resources?|memory|cpu)\b|\btop\s+apps\b", re.I),
        Intent.APP_USAGE, False),
    (re.compile(r"\b(list|show)\b.*\b(process(?:es)?|running (?:apps|programs|tasks)|task manager)\b", re.I),
        Intent.LIST_PROCESSES, False),
    (re.compile(r"\b(kill|terminate|force quit|force close|close|quit|end task|band karo)\b\s+\S+"
                r"|^\S+\s+(?:band|close)\s+karo\W*$", re.I),
        Intent.KILL_PROCESS, False),
    (re.compile(r"\b(what(?:'s| is)?\s+(?:the\s+)?(?:current\s+)?(?:time|date|day)|time kya|date kya|kitne baje|aaj kya)\b|^\W*(?:time|date)\W*$", re.I),
        Intent.TELL_TIME, False),
    (re.compile(r"\b(ml|intent\s+model)\b.*\b(evaluat|status|metrics|accuracy)\b", re.I),
        Intent.ML_STATUS, False),

    # ── Media / search ──
    (re.compile(r"\b(play|sunao|gana)\b.*(music|song|songs|track|youtube)|^\s*play\s+\S+", re.I),
        Intent.PLAY_MUSIC, True),
    (re.compile(r"\b(search|google|bing|lookup|look up|find out|pata karo)\b(?!.*file)", re.I),
        Intent.WEB_SEARCH, True),

    # ── Memory ──
    (re.compile(r"^\s*(?:please\s+|pls\s+)?(?:remember|yaad rakho|note down|note)\b|\byaad rakho\b", re.I),
        Intent.REMEMBER_FACT, False),
    (re.compile(r"\bdo you remember\b|\bwhat did i (?:tell|say)\b|\brecall\b"
                r"|\b(what|when|who|where|which)\b.*\bmy\b|\b(mera|meri|mere)\b.*\b(kya|kab|kaun|kahan)\b", re.I),
        Intent.RECALL_FACT, False),

    # ── Open anything (keep late: very generic; supports English + Roman Urdu verb-last) ──
    (re.compile(r"\b(open|launch|start|run|chalao|kholo|khol)\b.*(\b(file|folder|dir|directory|drive)\b|" + _EXT + r")"
                r"|\b(\b(file|folder|dir|directory|drive)\b|" + _EXT + r").*\b(open|kholo|khol|chalao)\b", re.I),
        Intent.OPEN_FILE, False),
    (re.compile(r"^\s*(?:please\s+)?(?:open|launch|start|run|chalao|kholo|khol)\b\s+\S+"
                r"|^\s*[\w ._-]+\s+(?:kholo|khol\s+do|chalao|open\s+karo)\W*$", re.I),
        Intent.OPEN_APP, False),
]


def classify_intent_local(text: str) -> tuple[Intent, float]:
    """Fast rule-based classifier. Returns (intent, confidence)."""
    for pattern, intent, _ in _INTENT_PATTERNS:
        if pattern.search(text):
            return intent, 0.85
    return Intent.UNKNOWN, 0.0


# ─────────────────────────────────────────────
#  ENTITY EXTRACTOR
# ─────────────────────────────────────────────

_LEADING_FILLERS = {
    "the", "a", "an", "my", "meri", "mera", "mere", "apni", "apna", "please", "pls",
    "for", "me", "to", "of", "in", "inside", "from", "file", "files", "folder", "folders",
    "directory", "dir", "called", "named", "naam", "ka", "ki", "ko", "new", "all",
    "contents", "content", "items", "wala", "wali",
}
_TRAILING_FILLERS = {
    "folder", "folders", "directory", "dir", "file", "app", "application", "program",
    "please", "pls", "now", "kar", "karo", "do", "dena", "zara", "jaldi",
}

_LOCATIONS = "desktop|documents|downloads|pictures|music|videos|home"


def _clean_target(s: str) -> str:
    """Strip polite / structural filler words from a captured target."""
    s = s.strip().rstrip(".,!?;:").lstrip(",!?;:").strip()
    quoted = re.match(r"^[\"'“‘](.+?)[\"'”’]$", s)
    if quoted:
        return quoted.group(1).strip()
    words = s.split()
    changed = True
    while words and changed:
        changed = False
        if len(words) > 1 and words[0].lower() in _LEADING_FILLERS:
            words.pop(0)
            changed = True
        elif len(words) > 1 and words[-1].lower().rstrip(".,!?") in _TRAILING_FILLERS:
            words.pop()
            changed = True
    return " ".join(words).strip().strip("\"'")


def _split_location(s: str) -> tuple[str, str]:
    """'test on desktop' -> ('test', 'desktop')."""
    m = re.match(r"^(.*?)\s+(?:on|in|inside|under|at)\s+(?:the\s+|my\s+)?(" + _LOCATIONS + r")\b.*$", s, re.I)
    if m and m.group(1).strip():
        return m.group(1).strip(), m.group(2).lower()
    return s, ""


def extract_entities(text: str, intent: Intent) -> dict[str, Any]:
    ent: dict[str, Any] = {}
    t = text.strip()

    # ── Volume ────────────────────────────────
    if intent == Intent.SYSTEM_VOLUME:
        m = re.search(r"\b(\d{1,3})\s*%?", t)
        if m:
            ent["level"] = max(0, min(100, int(m.group(1))))
        if re.search(r"\b(up|increase|raise|louder|barha|barhao|badhao)\b", t, re.I):
            ent["direction"] = "up"
        elif re.search(r"\b(down|decrease|lower|reduce|quieter|kam|ghata|ghatao)\b", t, re.I):
            ent["direction"] = "down"
        if re.search(r"\bunmute\b", t, re.I):
            ent["unmute"] = True
        elif re.search(r"\bmute\b", t, re.I):
            ent["mute"] = True
        return ent

    # ── Web search ────────────────────────────
    if intent == Intent.WEB_SEARCH:
        m = re.search(
            r"\b(?:search|google|bing|lookup|look up|find out)\b"
            r"(?:\s+(?:on|in|using))?"
            r"(?:\s+(?:google|bing|duckduckgo|the web|the internet|web|internet))?"
            r"(?:\s+for)?\s+(.+)", t, re.I)
        if not m:
            m = re.search(r"^(.+?)\s+(?:ke baare mein |ke bare mein )?(?:pata karo|search karo)\W*$", t, re.I)
        query = _clean_target(m.group(1)) if m else t
        ent["query"] = query or t
        eng = re.search(r"\b(google|bing|youtube)\b", t, re.I)
        if eng:
            ent["engine"] = eng.group(1).lower()
        return ent

    # ── URL ───────────────────────────────────
    if intent == Intent.OPEN_URL:
        m = re.search(r"https?://\S+|www\.\S+|\b[\w-]+\.(?:com|org|net|io|pk|edu|gov|co)\b\S*", t, re.I)
        if m:
            raw = m.group(0).rstrip(".,!?;")
            ent["url"] = raw if raw.lower().startswith("http") else "https://" + raw
        return ent

    # ── Music ─────────────────────────────────
    if intent == Intent.PLAY_MUSIC:
        m = re.search(r"\b(?:play|sunao|gana)\s+(.+)", t, re.I)
        q = _clean_target(m.group(1)) if m else t
        q = re.sub(r"\s+(?:on|in)\s+youtube\b", "", q, flags=re.I).strip()
        ent["target"] = q or t
        return ent

    # ── Process ───────────────────────────────
    if intent == Intent.KILL_PROCESS:
        m = re.search(r"\b(?:kill|terminate|force quit|force close|close|quit|end task|band karo)\s+"
                      r"(?:the\s+)?(?:app\s+|process\s+|task\s+|window\s+)?([\w.\-]+)", t, re.I)
        if not m:
            m = re.match(r"^([\w.\-]+)\s+band karo\W*$", t, re.I)
        if m:
            name = m.group(1)
            ent["process"] = re.sub(r"\.exe$", "", name, flags=re.I)
        return ent

    # ── Memory ────────────────────────────────
    if intent == Intent.REMEMBER_FACT:
        m = re.search(r"\b(?:remember|yaad rakho|note down|note)\b\s*(?:that|ke|ki|ye|yeh)?\s*(.+)", t, re.I)
        fact = (m.group(1) if m else t).strip().rstrip(".!")
        ent["fact"] = fact
        sv = re.match(r"^(.+?)\s+(?:is|are|was|were|hai|hain)\s+(.+)$", fact, re.I)
        if sv:
            ent["subject"] = sv.group(1).strip()
            ent["value"] = re.sub(r"^(?:on|at)\s+", "", sv.group(2).strip(), flags=re.I)
        return ent

    if intent == Intent.RECALL_FACT:
        ent["query"] = t
        return ent

    if intent == Intent.ADD_TASK:
        m = re.search(r"\b(?:add|new|create|set|make)\s+(?:a\s+|an\s+|new\s+)*(?:task|todo|to-do|reminder)"
                      r"(?:\s+(?:to|for|that|called|named|:))?\s*(.*)$", t, re.I)
        if not m or not m.group(1).strip():
            m = re.search(r"\bremind me\s+(?:to|about)?\s*(.+)$", t, re.I)
        task = _clean_target(m.group(1)) if m and m.group(1).strip() else t
        ent["task"] = task
        return ent

    # ── File / app targets ────────────────────
    quoted = re.search(r"[\"'“‘](.+?)[\"'”’]", t)

    if intent in (Intent.OPEN_FILE, Intent.OPEN_APP):
        m = re.search(r"\b(?:open|launch|start|run|chalao|kholo|khol)\s+(.+)", t, re.I)
        if not m:
            m = re.match(r"^(?:mere\s+|meri\s+)?(.+?)\s+(?:kholo|khol\s+do|chalao|open\s+karo)\W*$", t, re.I)
        ent["target"] = quoted.group(1) if quoted else (_clean_target(m.group(1)) if m else "")
    elif intent == Intent.READ_FILE:
        # Filename-first Roman Urdu commands: filename + ka/ke content + action
        m = re.search(
            r"^\s*(.+?\.(?:txt|md|csv|log))\s+(?:ka|ke)\s+(?:content|contents)\s+(?:read|parho|parh|dikhao|dikhaao|show)(?:\s+karo)?\s*[.!?]*\s*$",
            t, re.I
        )
        if not m:
            m = re.search(
                r"\b(?:file|document)\s+(.+?\.(?:txt|md|csv|log))(?:\s+ko)?\s+(?:read|parho|parh|dikhao|dikhaao)(?:\s+karo)?\b",
                t, re.I
            )
        if not m:
            m = re.search(r"\b(?:read|open)\s+(?:the\s+)?(?:file\s+)?(.+)", t, re.I)
        if not m:
            m = re.search(r"\b(?:show|display)\s+(?:me\s+)?(?:the\s+)?(?:file\s+)?(?:content|contents)\s+(?:of\s+)?(.+)", t, re.I)
        if not m:
            m = re.search(r"\b(?:file|document)\s+(.+?)\s+(?:ka|ke)\s+(?:content|contents)\s+(?:dikhao|dikhaao|show|read)\b", t, re.I)
        ent["target"] = quoted.group(1) if quoted else (_clean_target(m.group(1)) if m else "")
    elif intent == Intent.FIND_FILE:
        # Detect folder location ("Downloads folder mein ...", "in Downloads") and extension ("PDF files", ".txt")
        loc_m = re.search(r"\b(" + _LOCATIONS + r")\b", t, re.I)
        ext_m = re.search(r"\b(pdf|txt|md|csv|log|py|json|docx?|xlsx?|png|jpg|mp3|mp4|zip)\s+files?\b", t, re.I)
        if loc_m and ext_m:
            ent["search_path"] = loc_m.group(1).lower()
            ent["extension"] = ext_m.group(1).lower()
            ent["target"] = ""
        else:
            m = re.search(r"\b(?:find|search(?: for)?|locate|dhundo|dhoondo|talash(?: karo)?)\s+(.+)", t, re.I)
            if not m:
                m = re.match(r"^(?:mere\s+|meri\s+)?(.+?)\s+(?:dhundo|dhoondo|talash(?:\s+karo)?)\W*$", t, re.I)
            raw_t = quoted.group(1) if quoted else (_clean_target(m.group(1)) if m else "")
            raw_t, loc = _split_location(raw_t)
            ent["target"] = _clean_target(raw_t)
            if loc:
                ent["search_path"] = loc
            elif loc_m:
                ent["search_path"] = loc_m.group(1).lower()
            if ext_m and not ent["target"]:
                ent["extension"] = ext_m.group(1).lower()
    elif intent == Intent.DELETE_FILE:
        m = re.search(r"\b(?:delete|remove|hata do|hatao|hata|mita do|mitao|mita)\s+(.+)", t, re.I)
        ent["target"] = quoted.group(1) if quoted else (_clean_target(m.group(1)) if m else "")
    elif intent == Intent.CREATE_FILE:
        m = re.search(r"\b(?:create|make|new|banao)\s+(.+)", t, re.I)
        raw = quoted.group(1) if quoted else (m.group(1) if m else "")
        raw, loc = _split_location(raw)
        ent["target"] = _clean_target(raw)
        if loc:
            ent["location"] = loc
    elif intent == Intent.LIST_DIR:
        m = re.search(r"\b(?:list|show|display|dikhao|dikhaao)\s+(.+)", t, re.I)
        target = quoted.group(1) if quoted else (_clean_target(m.group(1)) if m else "")
        if not target or target.lower() in _LEADING_FILLERS | _TRAILING_FILLERS:
            loc_m = re.search(r"\b(" + _LOCATIONS + r")\b", t, re.I)
            target = loc_m.group(1).lower() if loc_m else "."
        ent["target"] = target
    elif intent in (Intent.COPY_FILE, Intent.MOVE_FILE):
        m = re.search(r"\b(?:copy|move)\s+(.+?)\s+to\s+(.+)$", t, re.I)
        if m:
            ent["source"] = _clean_target(m.group(1))
            ent["destination"] = _clean_target(m.group(2))
    elif intent == Intent.RENAME_FILE:
        m = re.search(r"\brename\s+(.+?)\s+(?:to|as)\s+(.+)$", t, re.I)
        if m:
            ent["source"] = _clean_target(m.group(1))
            ent["new_name"] = _clean_target(m.group(2))
    elif intent == Intent.ORGANIZE_FOLDER:
        loc_m = re.search(r"\b(" + _LOCATIONS + r")\b", t, re.I)
        m = re.search(r"\borgani[sz]e\s+(?:the\s+|my\s+)?(.+?)(?:\s+folder)?\W*$", t, re.I)
        ent["target"] = loc_m.group(1).lower() if loc_m else (_clean_target(m.group(1)) if m else "downloads")
    elif intent == Intent.SEARCH_APPS:
        m = re.search(r"\b(?:search|find|list)\s+(?:installed\s+)?(?:apps?|applications?)\s*(.*)$", t, re.I)
        ent["target"] = _clean_target(m.group(1)) if m else ""
    elif intent == Intent.AUTO_LOCK_CONTROL:
        grace_m = re.search(r"\bgrace(?:\s+period)?\s*(?:to|of|=)?\s*(\d{1,3})", t, re.I)
        sev_m = re.search(r"\b(?:threshold|severity)\s*(?:to|of|=)?\s*(medium|high|critical)\b", t, re.I)
        conf_m = re.search(r"\b(?:confirmations?|corroborat\w*)\s*(?:to|of|=)?\s*(\d{1,2})", t, re.I)
        if re.search(r"\b(cancel|abort|false alarm)\b", t, re.I):
            ent["mode"] = "cancel"
        elif grace_m or sev_m or conf_m:
            ent["mode"] = "configure"
            if grace_m:
                ent["grace_seconds"] = int(grace_m.group(1))
            if sev_m:
                ent["min_severity"] = sev_m.group(1).lower()
            if conf_m:
                ent["confirmations"] = int(conf_m.group(1))
        elif re.search(r"\b(on|enable|arm|activate|start)\b", t, re.I):
            ent["mode"] = "enable"
        elif re.search(r"\b(off|disable|disarm|deactivate|stop)\b", t, re.I):
            ent["mode"] = "disable"
        elif re.search(r"\b(test|dry[\s-]?run|simulat)\b", t, re.I):
            ent["mode"] = "dry_run"
        else:
            ent["mode"] = "status"
    elif intent == Intent.BACKUP_CREATE:
        loc_m = re.search(r"\b(" + _LOCATIONS + r")\b", t, re.I)
        ent["target"] = loc_m.group(1).lower() if loc_m else "documents"
        # an explicit folder path (quoted, C:\...  or /...) wins over the shortcut names
        path_m = re.search(r'"([^"]+)"|([A-Za-z]:[\\/][^\s"\']*)|(~?/[^\s"\']+)', t)
        if path_m:
            ent["target"] = next(g for g in path_m.groups() if g)
    elif intent == Intent.BACKUP_RESTORE:
        id_m = re.search(r"\b(\d{8}_\d{6}\w*)\b", t)
        num_m = re.search(r"(?:#|\bno\.?\s*|\bnumber\s+)(\d{1,3})\b|\bbackup\s+(\d{1,3})\b", t, re.I)
        if id_m:
            ent["backup_ref"] = id_m.group(1)
        elif num_m:
            ent["backup_ref"] = num_m.group(1) or num_m.group(2)
        elif re.search(r"\b(latest|last|newest|recent)\b", t, re.I):
            ent["backup_ref"] = "latest"
        to_m = re.search(r"\b(?:to|into|in)\s+(?:my\s+|the\s+)?(" + _LOCATIONS + r")\b", t, re.I)
        if to_m:
            ent["restore_to"] = to_m.group(1).lower()
    elif intent in (Intent.LARGE_FILES, Intent.DUPLICATE_FILES):
        loc_m = re.search(r"\b(" + _LOCATIONS + r")\b", t, re.I)
        ent["target"] = loc_m.group(1).lower() if loc_m else ""
    elif intent == Intent.ADD_NOTE:
        m = re.search(r"\b(?:add|save|create|new|write)\s+(?:a\s+)?note\s*(?::|that|about)?\s*(.+)$", t, re.I)
        ent["content"] = (m.group(1).strip() if m else t)
    elif intent == Intent.ADD_REMINDER:
        m = re.search(r"\b(?:remind me|set (?:a )?reminder|add (?:a )?reminder)\s*(?:to|about)?\s*(.+)$", t, re.I)
        ent["description"] = (m.group(1).strip() if m else t)
    elif intent == Intent.COMPLETE_TASK:
        m = re.search(r"\b(?:complete|finish|done|mark)\s+(?:the\s+)?(?:task|todo)?\s*(.+)$", t, re.I)
        ent["target"] = _clean_target(m.group(1)) if m else t
    elif intent in (Intent.CODING_EXPLAIN, Intent.CODING_REVIEW):
        m = re.search(r"([\w./\\-]+\.py)\b", t, re.I)
        ent["target"] = m.group(1) if m else "main.py"
    elif intent == Intent.CODING_ERROR:
        ent["error_text"] = t

    return ent


# ─────────────────────────────────────────────
#  SYSTEM PROMPT BUILDER
# ─────────────────────────────────────────────

_PERSONALITY = {
    "butler": "an elite digital butler: highly intelligent, precise, lightly witty — one clever line at most, never sycophantic",
    "casual": "a friendly, relaxed, helpful companion — short and natural, a little humour is welcome",
    "formal": "a formal, professional executive assistant — concise, polite, no jokes",
}

_SYSTEM_PROMPT_TEMPLATE = """You are AETHER — the AI brain of a personal desktop assistant running on the user's {os_name} PC.
You serve {user}. Personality: {personality}.
Current date/time: {now}.

LANGUAGE: always reply in the language of the user's LAST message — English, Urdu script, or Romanised Urdu/Hinglish.

YOU CAN DO TWO THINGS
1) CHAT — answer questions, explain, calculate, write, advise, translate. Just answer in plain text. Keep it short unless asked for detail.
2) ACT — control the computer with tools.

HOW TO USE TOOLS
• To act, reply with ONLY one JSON object (no markdown fences, no text around it):
  {{"tool": "<name>", "args": {{...}}, "say": "<one short sentence for the user>"}}
• "say" is shown/spoken after the action succeeds — same language as the user, natural, short.
• After an information tool (read_file, find_file, list_directory, list_processes, web_search) you will get a TOOL_RESULT message. Then answer the user in plain text — summarise, don't dump raw output unless asked.
• If you get TOOL_ERROR, recover if you can (for example call find_file when a path was not found) or explain the problem simply. Never invent tool results.
• Don't use a tool for plain questions or small talk — just answer.
• delete_file, shutdown_computer and restart_computer automatically ask the user for confirmation; you do not need to ask yourself.
• Use remember_fact when the user tells you something personal to remember; use add_task for to-dos/reminders.

TOOLS
- open_app(name)                       open an application, or a folder like Downloads / Desktop
- open_file(path)                      open a file or folder
- find_file(name, extension, search_path)  search drives/folders for files by name or extension
- read_file(path)                      read the text of a supported file (.txt, .md, .csv, .log)
- list_directory(path)                 list a folder (Desktop / Downloads / Documents… or a full path)
- create_file(path, content)           create a file or folder (relative paths go to the Desktop)
- copy_file(source, destination)       copy a file or folder safely
- move_file(source, destination)       move a file or folder safely (needs confirmation)
- rename_file(source, new_name)        rename a file or folder (needs confirmation)
- organize_folder(path)                organize loose files in a folder by category (needs confirmation)
- delete_file(path)                    move a file/folder to the Recycle Bin (needs confirmation)
- system_volume(level, direction, mute, unmute)   level 0-100, direction "up"/"down"; no args = report current volume
- pc_health()                          live CPU, RAM, disk, battery, temperature, uptime, and alerts
- search_apps(query)                   search installed applications
- app_usage()                          top running apps by CPU and RAM
- list_startup_apps()                  inspect Windows startup entries
- security_scan()                      run defensive Security Guard process/session/ransomware scan
- ransomware_status()                  ransomware detector status and watched folders
- ransomware_simulate()                run harmless ransomware detection simulation test
- auto_lock(mode, min_severity?, grace_seconds?, confirmations?)  mode: "status" | "enable" (asks the user to confirm) | "disable" | "dry_run" | "cancel" (abort a pending lock) | "configure"
- storage_analyze()                    analyze disk usage and warnings
- backup_create(folder)                create a verified versioned backup of a folder
- backup_list()                        list saved backups
- backup_restore(backup_id?, target_dir?)  START a safe restore: it verifies the backup and shows a preview, then the USER must confirm. It never restores by itself
- daily_summary()                      tasks, reminders, notes, and stored facts summary
- add_note(content) / list_notes()     manage personal notes
- add_reminder(description, remind_at) set a reminder
- explain_code(path) / review_code(path) / analyze_project()   safe Python code analysis
- permissions_status()                 view protected paths, protected processes, and policies
- web_search(query, engine)            engine: google | bing | youtube | duckduckgo
- open_url(url)                        open a website
- play_music(query)                    search/play a song on YouTube
- list_processes()                     running processes
- kill_process(name)                   close a running program (protected system processes blocked)
- remember_fact(name, value)           e.g. name "my birthday", value "July 15"
- add_task(description)                add a to-do / reminder
- shutdown_computer() / restart_computer()   (needs confirmation)

WHAT YOU KNOW ABOUT THE USER
{facts}

PENDING TASKS
{tasks}
"""


def build_system_prompt(kernel: AetherKernel, query: str) -> str:
    import platform
    try:
        ents = kernel.memory.list_entities(limit=25)
        facts = "\n".join(
            f"- {e['value']}" if e["name"] == e["value"][:80].lower() else f"- {e['name']}: {e['value']}"
            for e in ents
        ) or "(nothing stored yet)"
    except Exception:
        facts = "(unavailable)"
    try:
        pend = kernel.memory.pending_tasks()
        tasks = "\n".join(f"- {t['description']}" for t in pend[:10]) or "(none)"
    except Exception:
        tasks = "(unavailable)"

    return _SYSTEM_PROMPT_TEMPLATE.format(
        os_name={"Darwin": "macOS"}.get(platform.system(), platform.system()),
        user=kernel.user,
        personality=_PERSONALITY.get(getattr(kernel.config, "personality_mode", "butler"), _PERSONALITY["butler"]),
        now=datetime.now().strftime("%A, %d %B %Y, %I:%M %p"),
        facts=facts,
        tasks=tasks,
    )


# ─────────────────────────────────────────────
#  LLM PROVIDER HELPERS
# ─────────────────────────────────────────────

class LLMUnavailable(RuntimeError):
    """Raised when no configured LLM provider could answer."""


_ANTHROPIC_DEFAULT_MODEL = "claude-sonnet-4-20250514"
_OPENAI_DEFAULT_MODEL    = "gpt-4o"
_GEMINI_DEFAULT_MODEL    = "gemini-2.5-flash"

_ENDPOINTS = {
    "openai":   "https://api.openai.com/v1/chat/completions",
    "deepseek": "https://api.deepseek.com/chat/completions",
}

_ADDRESS_RE = re.compile(r"^\s*(?:(?:hey|hi|hello|ok|okay|yo)\s+)?aether\b[\s,.:!\-]*", re.I)


def _strip_addressing(text: str) -> str:
    """'Hey AETHER, open chrome' -> 'open chrome' (keeps 'Hello AETHER' intact)."""
    stripped = _ADDRESS_RE.sub("", text, count=1).strip()
    return stripped or text


def _provider_for_model(name: str) -> str:
    n = (name or "").lower()
    if n.startswith("gemini"):
        return "gemini"
    if "deepseek" in n:
        return "deepseek"
    if n.startswith(("gpt", "o1", "o3", "o4", "chatgpt")):
        return "openai"
    return "anthropic"


_CONFIRM_INTENTS = {
    Intent.DELETE_FILE,
    Intent.MOVE_FILE,
    Intent.RENAME_FILE,
    Intent.ORGANIZE_FOLDER,
    Intent.SYSTEM_SHUTDOWN,
    Intent.SYSTEM_RESTART,
}


# ─────────────────────────────────────────────
#  BRAIN CLASS
# ─────────────────────────────────────────────

class AetherBrain:
    """
    Orchestrates intent parsing, LLM calls, tool dispatch, and self-correction.
    Thread-safe — designed to run inference on a background daemon thread.
    """

    def __init__(self, kernel: AetherKernel):
        self.kernel     = kernel
        self.cfg        = kernel.config
        self.memory     = kernel.memory
        self.bus        = kernel.bus
        self._lock      = threading.Lock()
        self._engine    = None
        self._last_llm_error = ""
        self.last_provider   = ""
        self._local: Optional[LocalLLMProvider] = None  # local llama.cpp brain (created on first use)
        self._local_lock = threading.RLock()
        self.last_route: dict = {}                      # what actually answered last: kind/provider/model/fallback/ok
        self._last_status_sig: tuple = ()
        self.last_status: dict = {}
        self._history: list[dict] = []                 # short-term conversation (role/content)
        self._pending: Optional[dict] = None           # action waiting for the user's yes/no
        self._restore_flow: Optional[dict] = None      # multi-step backup-restore conversation
        self._speech_overrides: dict[str, str] = {}    # full on-screen reply -> short text to speak aloud
        self._blocked: dict[str, float] = {}           # provider -> monotonic time until retry
        self._ml = None                                # lazy-loaded MLIntentClassifier
        log.info("Brain subsystem initialised.")

    def _get_ml(self):
        if self._ml is None:
            try:
                from ml_intent import MLIntentClassifier
                thresh = float(getattr(self.cfg, "ml_confidence_threshold", 0.55))
                self._ml = MLIntentClassifier(confidence_threshold=thresh)
            except Exception as exc:
                log.warning(f"ML intent classifier unavailable: {exc}")
                self._ml = False
        return self._ml if self._ml is not False else None

    # ─────────────────────────────────────────
    #  AI STATE
    # ─────────────────────────────────────────

    @property
    def ai_mode(self) -> str:
        """auto | online | offline | off (rules only; --no-ai)."""
        return normalize_ai_mode(getattr(self.cfg, "ai_mode", "auto"))

    @property
    def ai_enabled(self) -> bool:
        return self.ai_mode != "off"

    @ai_enabled.setter
    def ai_enabled(self, value: bool) -> None:
        # Compatibility with the old ON/OFF switch: ON keeps a real mode (or goes back to auto), OFF = rules only.
        self.cfg.ai_mode = (self.ai_mode if self.ai_mode != "off" else "auto") if value else "off"
        log.info(f"AI brain {'enabled' if value else 'disabled (rules-only mode)'}.")

    def set_ai_mode(self, mode: str, persist: bool = True) -> str:
        """
        Switch between auto / online / offline. Validates, remembers the choice (preferences.json), starts
        loading the local model in the background when it is going to be needed, and frees its RAM when
        switching to online-only. Raises ValueError for an unknown mode.
        """
        m = self.cfg.set_ai_mode(mode, persist=False)
        if persist:
            try:
                self.cfg.save()
            except Exception as exc:                      # the mode still applies for this session
                log.warning(f"Could not save the AI mode: {exc}")
        self.last_route = {}
        self._last_llm_error = ""
        self._blocked.clear()
        log.info(f"AI mode set to {m.upper()}.")
        try:
            if m == "online":
                if self._local is not None:
                    threading.Thread(target=self._local.unload, name="AETHER-LocalAI-Unload", daemon=True).start()
            else:
                self.start_local_ai_if_needed()
        except Exception as exc:
            log.warning(f"Local AI could not be prepared: {exc}")
        self._publish_ai_status(force=True)
        return m

    # ── local AI access ──

    def _get_local(self) -> LocalLLMProvider:
        with self._local_lock:
            if self._local is None:
                # Attach the status listener AFTER construction: the constructor itself reports a first state,
                # and the listener needs self._local to exist (otherwise it would re-enter this method).
                provider = LocalLLMProvider(self.cfg)
                self._local = provider
                provider.add_listener(lambda s, d: self._publish_ai_status(force=True))
            return self._local

    def _cloud_usable(self) -> bool:
        """At least one cloud provider has a key and is not in its failure cool-down."""
        now = time.monotonic()
        return any(self._blocked.get(p, 0.0) <= now for p, _, _ in self._provider_chain())

    def _local_will_answer(self) -> bool:
        """True when the LOCAL model is going to handle the next message (so slow cloud-style handling is moot)."""
        mode = self.ai_mode
        if mode == "offline":
            return True
        return mode == "auto" and not self._cloud_usable()

    def start_local_ai_if_needed(self) -> bool:
        """Begin loading the local model in the background if the current mode is going to use it. Never blocks."""
        if self.ai_mode == "offline" or (self.ai_mode == "auto" and not self._cloud_usable()):
            return self._get_local().start_async()
        return False

    def shutdown_ai(self) -> None:
        """Application exit: stop the local engine process so no model is left in RAM."""
        local, self._local = self._local, None
        if local is not None:
            try:
                local.shutdown()
            except Exception as exc:
                log.warning(f"Local AI shutdown problem: {exc}")

    # ── status (single source of truth for GUI, console, help) ──

    _PROVIDER_LABEL = {"gemini": "Gemini", "deepseek": "DeepSeek", "anthropic": "Claude", "openai": "OpenAI"}

    def _label(self, provider: str) -> str:
        return self._PROVIDER_LABEL.get(provider, provider.title())

    @staticmethod
    def _local_phrase(ls: dict) -> str:
        st = ls.get("state", "")
        if st == "ready":
            return "Local AI ready"
        if st == "loading":
            return "Loading local model…"
        if st == "model_missing":
            return "Local model not found"
        if st == "engine_missing":
            return "Local engine (llama-server) not found"
        if st == "error":
            return f"Local AI error: {str(ls.get('detail', ''))[:90]}"
        return "Local AI idle (loads when needed)"

    def _status_line(self, mode: str, chain: list, ls: dict, route: dict) -> str:
        names = ", ".join(self._label(p) for p, _, _ in chain)
        used_cloud = route.get("ok") and route.get("kind") == "cloud"
        used_local = route.get("ok") and route.get("kind") == "local"
        failed = bool(route) and not route.get("ok")
        if mode == "off":
            return "RULES ONLY — AI brain switched off"
        if mode == "online":
            if not chain:
                return "ONLINE — No cloud AI key configured"
            if used_cloud:
                return f"ONLINE — Using {self._label(route.get('provider', ''))}"
            if failed:
                return "ONLINE — Cloud provider unavailable"
            return f"ONLINE — Ready ({names})"
        if mode == "offline":
            return f"OFFLINE — {self._local_phrase(ls)}"
        # auto
        if used_cloud:
            return f"AUTO — Using {self._label(route.get('provider', ''))}"
        if route.get("cloud_failed") and not used_local:
            return f"AUTO — Cloud unavailable; {self._local_phrase(ls)}"
        if used_local and route.get("fallback"):
            return "AUTO — Cloud unavailable, using Local AI"
        if used_local:
            return "AUTO — No cloud key, using Local AI" if not chain else "AUTO — Using Local AI"
        if failed:
            return "AUTO — Cloud and Local AI both unavailable"
        if chain:
            return f"AUTO — Cloud AI first ({names}); {self._local_phrase(ls)} as backup"
        return f"AUTO — No cloud key; {self._local_phrase(ls)}"

    def ai_status_snapshot(self) -> dict:
        mode = self.ai_mode
        chain = self._provider_chain()
        local = self._local if self._local is not None else (self._get_local() if mode in ("auto", "offline") else None)
        ls = local.status() if local is not None else {"state": "unused", "detail": "", "model": "—",
                                                       "available": False, "ready": False}
        route = dict(self.last_route) if self.last_route.get("mode") == mode else {}
        local_ok = ls["state"] in ("ready", "stopped", "loading")        # installed and not in an error state
        if mode == "off":
            healthy = False
        elif mode == "online":
            healthy = bool(chain) and not (route and not route.get("ok"))
        elif mode == "offline":
            healthy = local_ok
        else:
            healthy = (bool(chain) and not route.get("cloud_failed")) or local_ok
        return {
            "mode": mode,
            "healthy": healthy,                       # can the current mode answer right now? (GUI colour)
            "line": self._status_line(mode, chain, ls, route),
            "cloud_configured": bool(chain),
            "cloud_providers": [p for p, _, _ in chain],
            "local_state": ls["state"], "local_detail": ls["detail"], "local_model": ls["model"],
            "local_available": ls["available"],
            "active": route.get("kind", "none") if route.get("ok") else "none",
            "fallback": bool(route.get("fallback")),
            "provider": route.get("provider", ""), "model": route.get("model", ""),
            "ok": bool(route.get("ok")), "error": self._last_llm_error,
        }

    def _publish_ai_status(self, force: bool = False) -> None:
        """Tell the console/GUI what the AI brain is doing — only when something visible changed."""
        try:
            snap = self.ai_status_snapshot()
        except Exception:
            return
        sig = (snap["mode"], snap["line"], snap["error"])
        if not force and sig == self._last_status_sig:
            return
        self._last_status_sig = sig
        self.bus.publish(Events.AI_STATUS, snap)

    def _set_route(self, kind: str, provider: str, model: str, ok: bool, fallback: bool = False) -> None:
        self.last_route = {"mode": self.ai_mode, "kind": kind, "provider": provider, "model": model,
                           "ok": ok, "fallback": fallback}
        self._publish_ai_status()

    def ai_status(self) -> dict:
        chain = self._provider_chain()
        snap = self.ai_status_snapshot()
        return {
            "enabled":   self.ai_enabled,
            "providers": [f"{p}:{m}" for p, m, _ in chain],
            "active":    self.last_provider,
            "error":     self._last_llm_error,
            "mode":      snap["mode"],
            "line":      snap["line"],
            "local_state": snap["local_state"],
        }

    # ─────────────────────────────────────────
    #  PUBLIC ENTRY POINT
    # ─────────────────────────────────────────

    def process(self, raw_text: str) -> str:
        """
        Main pipeline  —  the AI is the primary brain:

          0. A pending yes/no confirmation?  (delete / shutdown / restart)
          1. AI brain: the LLM understands the request, chats, calls tools,
             reads the results and answers (multi-step, self-correcting).
          2. Rule-based engine: offline backup, used only when the AI is
             switched off or unreachable.
        """
        log.info(f"Brain processing: '{raw_text}'")
        self.bus.publish(Events.AETHER_THINKING, raw_text)
        self.memory.record("user", raw_text)

        response: Optional[str] = None
        try:
            text = _strip_addressing(raw_text)
            lang = detect_language(text)

            # 0 — confirmation of a sensitive action
            response = self._handle_restore_flow(text)
            if response is None:
                response = self._handle_pending(text)

            # 0b — help / "show available commands": answered locally from the command registry.
            # It never needs the AI, so it runs BEFORE the AI step (no cloud call, works with no API key).
            if response is None and parse_help_request(text) is not None:
                response = self._handle_help(text)

            # 0c — "ai status" / "set ai mode to offline": local and strict, never depends on an AI being reachable.
            if response is None:
                mode_req = parse_ai_mode_request(text)
                if mode_req is not None:
                    response = self._handle_ai_mode(mode_req)

            # 1 — AI brain (cloud and/or local, depending on the mode: auto / online / offline)
            if response is None and self._ai_possible():
                # A small local model on a laptop CPU is slow, so clear commands ("open chrome", "check my pc
                # health") run instantly through the rule engine when the LOCAL brain would be the one answering.
                if self._local_will_answer() and getattr(self.cfg, "local_rules_first", True):
                    response = self._try_rules_first(text, lang)
                if response is None:
                    try:
                        response = self._ai_pipeline(text, lang)
                    except LLMUnavailable as exc:
                        log.warning(f"AI brain unavailable, using rule engine: {exc}")
                    except Exception as exc:
                        log.error(f"AI pipeline error: {exc}", exc_info=True)

            # 2 — rule engine + ML intent classifier (offline backup)
            if response is None:
                intent, confidence = classify_intent_local(text)
                if intent == Intent.UNKNOWN or confidence < 0.5:
                    ml = self._get_ml()
                    if ml is not None:
                        pred = ml.predict(text)
                        if not pred.below_threshold and pred.intent != "UNKNOWN":
                            mapped = getattr(Intent, pred.intent, None)
                            if mapped is not None:
                                intent = mapped
                                confidence = pred.confidence
                                log.info(f"ML intent match: {intent.name} ({confidence:.2f})")
                if intent == Intent.UNKNOWN or confidence < 0.5:
                    response = self._offline_fallback(text, lang)
                else:
                    entities = extract_entities(text, intent)
                    response = self._route_to_action(intent, entities, text, lang)
        except Exception as exc:                       # never leave the UI hanging
            log.error(f"Brain pipeline error: {exc}", exc_info=True)
            response = f"Something went wrong while handling that: {exc}"

        self.memory.record("assistant", response)
        self.bus.publish(Events.AETHER_REPLY, response)
        return response

    # ─────────────────────────────────────────
    #  AI BRAIN  (agent loop: think → act → observe → answer)
    # ─────────────────────────────────────────

    _QUERY_TOOLS   = {
        "read_file", "find_file", "advanced_search", "list_directory", "list_processes",
        "pc_health", "web_search", "search_apps", "app_usage", "list_startup_apps",
        "security_scan", "ransomware_status", "ransomware_simulate", "storage_analyze",
        "find_large_files", "find_duplicates", "cleanup_preview", "backup_list",
        "backup_verify", "daily_summary", "list_notes", "explain_code", "review_code",
        "analyze_project", "permissions_status",
    }
    _MAX_STEPS       = 4
    _MAX_CORRECTIONS = 1          # times the model may be asked to repair a malformed tool call
    _HISTORY_LIMIT   = 16

    def _ai_possible(self) -> bool:
        """Is any AI brain usable right now? (cloud key and/or an installed local model, depending on the mode)"""
        mode = self.ai_mode
        if mode == "off":
            return False
        if mode == "online":
            return bool(self._provider_chain())
        if mode == "offline":
            return self._get_local().is_available()
        return bool(self._provider_chain()) or self._get_local().is_available()

    def _try_rules_first(self, text: str, lang: str) -> Optional[str]:
        """Run an unmistakable rule-engine command directly. None = not a clear command, let the AI handle it."""
        intent, confidence = classify_intent_local(text)
        if intent in (Intent.UNKNOWN, Intent.CHITCHAT) or confidence < 0.5:
            return None
        log.info(f"Local brain: running rule-engine command {intent.name} directly")
        return self._route_to_action(intent, extract_entities(text, intent), text, lang)

    def _ai_pipeline(self, text: str, lang: str) -> str:
        """
        Let the LLM drive. It answers directly, or emits a JSON tool call. We run the
        tool; for information tools (and on errors) the result goes back to the LLM so
        it can summarise, retry differently, or call another tool.
        """
        system   = build_system_prompt(self.kernel, text)
        messages = list(self._history) + [{"role": "user", "content": text}]
        final, last_result = "", ""
        seen: set[tuple] = set()
        corrections = 0

        for step in range(self._MAX_STEPS):
            raw  = self._complete_messages(messages, system)
            call = self._parse_tool_call(raw)

            if call is None:
                if self._looks_like_tool_json(raw):
                    if corrections < self._MAX_CORRECTIONS:       # nothing is executed; the model gets one chance to fix it
                        corrections += 1
                        log.warning("AI returned malformed tool JSON — asking the model to correct it (nothing was run)")
                        messages.append({"role": "assistant", "content": raw})
                        messages.append({"role": "user", "content": (
                            "TOOL_ERROR: your last message looked like a tool call but was not valid JSON, so it was NOT run. "
                            "Reply again with ONE valid JSON object {\"tool\": \"name\", \"args\": {...}} and nothing else, "
                            "or answer in plain text.")})
                        continue
                    raise LLMUnavailable("model returned malformed tool JSON")
                final = self._strip_fences(raw)
                break

            tool   = str(call.get("tool", "")).strip()
            say    = str(call.get("say", "") or "").strip()
            intent = self._tool_name_to_intent(tool)
            log.info(f"AI step {step + 1}: tool={tool!r} args={call.get('args')}")

            if intent == Intent.UNKNOWN:
                messages += [
                    {"role": "assistant", "content": raw},
                    {"role": "user", "content": f"TOOL_ERROR: unknown tool '{tool}'. Answer in plain text."},
                ]
                continue

            entities = self._normalise_tool_args(tool, call.get("args", {}))
            sig = (tool, json.dumps(entities, sort_keys=True, default=str))
            if sig in seen:                                   # model is looping
                final = last_result or say or "Done."
                break
            seen.add(sig)

            if intent in _CONFIRM_INTENTS:
                return self._ask_confirmation(intent, entities, text, lang)

            result, ok = self._execute(intent, entities, text, lang)
            last_result = result

            if tool in self._QUERY_TOOLS or not ok:
                label = "TOOL_RESULT" if ok else "TOOL_ERROR"
                messages += [
                    {"role": "assistant", "content": raw},
                    {"role": "user", "content": f"{label}({tool}): {result[:3000]}\n"
                                                "Now reply to the user (plain text, concise, user's language)."},
                ]
                continue

            # a restore preview/question must reach the user verbatim, never be re-worded by the model
            final = result if intent == Intent.BACKUP_RESTORE else (say or result)   # action succeeded
            break
        else:
            final = last_result or "Done."

        final = final or last_result or "Done."
        self._remember_turn(text, final)
        return final

    def _remember_turn(self, user_text: str, reply: str) -> None:
        self._history += [{"role": "user", "content": user_text},
                          {"role": "assistant", "content": reply}]
        del self._history[:-self._HISTORY_LIMIT]

    @staticmethod
    def _strip_fences(text: str) -> str:
        t = text.strip()
        if t.startswith("```"):
            t = re.sub(r"^```[a-zA-Z]*\n?", "", t)
            t = re.sub(r"\n?```$", "", t)
        return t.strip()

    @staticmethod
    def _looks_like_tool_json(text: str) -> bool:
        t = text.strip().lstrip("`").lstrip()
        return t.startswith("{") and '"tool"' in t

    def _execute(self, intent: Intent, entities: dict, raw_text: str, lang: str) -> tuple[str, bool]:
        """Run one action; never raises. Returns (result_text, ok)."""
        try:
            return str(self._dispatch(intent, entities, raw_text, lang) or "Done."), True
        except Exception as exc:
            log.warning(f"Tool execution failed ({intent.name}): {exc}")
            return f"{type(exc).__name__}: {exc}", False

    # ── sensitive-action confirmation ─────────

    def _ask_confirmation(self, intent: Intent, entities: dict, text: str, lang: str) -> str:
        self._pending = {"intent": intent, "entities": entities, "text": text,
                         "lang": lang, "ts": time.monotonic()}
        what = {
            Intent.DELETE_FILE:     f"move '{entities.get('target', '?')}' to the Recycle Bin",
            Intent.MOVE_FILE:       f"move '{entities.get('source', '?')}' to '{entities.get('destination', '?')}'",
            Intent.RENAME_FILE:     f"rename '{entities.get('source', '?')}' to '{entities.get('new_name', '?')}'",
            Intent.ORGANIZE_FOLDER: f"organize files inside '{entities.get('target', '?')}' into category folders",
            Intent.SYSTEM_SHUTDOWN: "shut down the computer",
            Intent.SYSTEM_RESTART:  "restart the computer",
        }.get(intent, intent.name.lower())
        return f"That will {what}. Say 'yes' to confirm or 'no' to cancel."

    _YES = re.compile(r"^\W*(yes|yeah|yep|yup|sure|confirm|confirmed|go ahead|do it|ok|okay|haan|han|ji|jee|theek hai|kar do)\W*$", re.I)
    _NO  = re.compile(r"^\W*(no|nope|cancel|stop|abort|never mind|nahi|nahin|na|mat karo|rehne do)\W*$", re.I)

    def _handle_pending(self, text: str) -> Optional[str]:
        pend = self._pending
        if not pend:
            return None
        self._pending = None
        if time.monotonic() - pend["ts"] > 60:
            return None                                         # expired — treat as a normal message
        if self._YES.match(text):
            result, ok = self._execute(pend["intent"], pend["entities"], pend["text"], pend["lang"])
            return result if ok else f"I couldn't do that: {result}"
        if self._NO.match(text):
            return "Cancelled. Nothing was changed."
        return None                                             # something else — carry on normally

    # ─────────────────────────────────────────
    #  ACTION ROUTER
    # ─────────────────────────────────────────

    def _get_engine(self):
        if self._engine is None:
            from actions import ActionEngine   # lazy: avoids circular import at load
            self._engine = ActionEngine(self.kernel)
        return self._engine

    def _route_to_action(
        self,
        intent: Intent,
        entities: dict,
        raw_text: str,
        lang: str,
    ) -> str:
        """Rule-engine entry: confirmation gate + dispatch + rule-based self-correction."""
        if intent in _CONFIRM_INTENTS:
            return self._ask_confirmation(intent, entities, raw_text, lang)
        try:
            return self._dispatch(intent, entities, raw_text, lang) or "Done."
        except Exception as exc:
            return self._self_correct(intent, entities, raw_text, lang, exc)

    def _dispatch(
        self,
        intent: Intent,
        entities: dict,
        raw_text: str,
        lang: str,
    ) -> str:
        """Run the action for an intent (raises on failure)."""
        engine = self._get_engine()
        target = entities.get("target", "")

        dispatch_map = {
            Intent.OPEN_FILE:       lambda: engine.open_file(target),
            Intent.OPEN_APP:        lambda: engine.open_app(target),
            Intent.READ_FILE:       lambda: engine.read_file(target),
            Intent.FIND_FILE:       lambda: (
                engine.advanced_search(
                    name=target,
                    extension=entities.get("extension", ""),
                    content_query=entities.get("content_query", ""),
                    search_path=entities.get("search_path", ""),
                )
                if (entities.get("extension") or entities.get("content_query") or entities.get("search_path"))
                else engine.find_file(target)
            ),
            Intent.DELETE_FILE:     lambda: engine.delete_file(target),
            Intent.CREATE_FILE:     lambda: engine.create_file(
                                        target, entities.get("content", ""), entities.get("location", "")),
            Intent.LIST_DIR:        lambda: engine.list_directory(target or "."),
            Intent.COPY_FILE:       lambda: engine.copy_file(entities.get("source", ""), entities.get("destination", "")),
            Intent.MOVE_FILE:       lambda: engine.move_file(entities.get("source", ""), entities.get("destination", "")),
            Intent.RENAME_FILE:     lambda: engine.rename_file(entities.get("source", ""), entities.get("new_name", "")),
            Intent.ORGANIZE_FOLDER: lambda: engine.organize_folder(target or "downloads"),
            Intent.FILE_HISTORY:    lambda: engine.file_operation_history(),
            Intent.SYSTEM_VOLUME:   lambda: engine.set_volume(
                                        entities.get("level"),
                                        entities.get("direction"),
                                        entities.get("mute", False),
                                        entities.get("unmute", False),
                                    ),
            Intent.SYSTEM_SHUTDOWN: lambda: engine.shutdown_system(),
            Intent.SYSTEM_RESTART:  lambda: engine.restart_system(),
            Intent.LIST_PROCESSES:  lambda: engine.list_processes(),
            Intent.KILL_PROCESS:    lambda: engine.kill_process(entities.get("process", "")),
            Intent.PC_HEALTH:       lambda: engine.get_pc_health(),
            Intent.PC_HEALTH_HISTORY: lambda: engine.get_health_history(),
            Intent.SEARCH_APPS:     lambda: engine.apps.format_search_apps(target),
            Intent.APP_USAGE:       lambda: engine.apps.running_apps_usage(),
            Intent.STARTUP_APPS:    lambda: engine.apps.list_startup_apps(),
            Intent.FAVORITE_APPS:   lambda: engine.apps.list_favorites(),
            Intent.SECURITY_SCAN:   lambda: engine.security.run_security_scan(),
            Intent.RANSOMWARE_STATUS: lambda: engine.ransomware.status_report(),
            Intent.RANSOMWARE_SIM:  lambda: engine.ransomware.format_simulation_report(
                                        engine.ransomware.run_harmless_simulation()),
            Intent.SECURITY_HISTORY: lambda: engine.security.security_history(),
            Intent.AUTO_LOCK_CONTROL: lambda: self._handle_autolock(engine, entities),
            Intent.PERMISSIONS_STATUS: lambda: engine.permissions.format_summary(),
            Intent.AUDIT_LOG:       lambda: engine.permissions.format_audit_log(),
            Intent.BACKUP_CREATE:   lambda: self._handle_backup_create(engine, target),
            Intent.BACKUP_LIST:     lambda: self._handle_backup_list(engine),
            Intent.BACKUP_VERIFY:   lambda: self._handle_backup_verify(engine),
            Intent.BACKUP_RESTORE:  lambda: self._begin_restore(engine, entities),
            Intent.STORAGE_ANALYZE: lambda: engine.storage.analyze_disks(),
            Intent.LARGE_FILES:     lambda: engine.storage.format_large_files(
                                        str(engine._shortcut(target)) if target and engine._shortcut(target) else ""),
            Intent.DUPLICATE_FILES: lambda: engine.storage.format_duplicates(
                                        str(engine._shortcut(target or "downloads") or engine._shortcut("documents"))),
            Intent.CLEANUP_PREVIEW: lambda: engine.storage.preview_cleanup(),
            Intent.WEB_SEARCH:      lambda: engine.web_search(entities.get("query", raw_text), entities.get("engine", "")),
            Intent.OPEN_URL:        lambda: engine.open_url(entities.get("url", "")),
            Intent.PLAY_MUSIC:      lambda: engine.play_music(target or raw_text),
            Intent.REMEMBER_FACT:   lambda: self._handle_remember(entities, raw_text),
            Intent.RECALL_FACT:     lambda: self._handle_recall(entities, raw_text, lang),
            Intent.ADD_TASK:        lambda: self._handle_add_task(entities, raw_text),
            Intent.SHOW_TASKS:      lambda: self._handle_show_tasks(),
            Intent.COMPLETE_TASK:   lambda: engine.productivity.complete_task(target),
            Intent.ADD_NOTE:        lambda: engine.productivity.add_note(entities.get("content", raw_text)),
            Intent.SHOW_NOTES:      lambda: engine.productivity.list_notes(),
            Intent.ADD_REMINDER:    lambda: engine.productivity.add_reminder(entities.get("description", raw_text)),
            Intent.SHOW_REMINDERS:  lambda: engine.productivity.list_reminders(),
            Intent.DAILY_SUMMARY:   lambda: engine.productivity.daily_summary(),
            Intent.RUN_ROUTINE:     lambda: engine.productivity.run_routine(target or "morning", executor=self.process),
            Intent.CODING_EXPLAIN:  lambda: engine.coder.explain_file(target or "main.py"),
            Intent.CODING_REVIEW:   lambda: engine.coder.review_code(target or "main.py"),
            Intent.CODING_PROJECT:  lambda: engine.coder.analyze_project(),
            Intent.CODING_ERROR:    lambda: engine.coder.analyze_error(entities.get("error_text", raw_text)),
            Intent.ML_STATUS:       lambda: self._handle_ml_status(),
            Intent.HELP:            lambda: self._handle_help(raw_text),
            Intent.AI_MODE_CONTROL: lambda: self._handle_ai_mode(parse_ai_mode_request(raw_text) or ("status", None)),
            Intent.TELL_TIME:       lambda: self._handle_time(raw_text),
            Intent.GREETING:        lambda: self.kernel.greet(),
            Intent.FAREWELL:        lambda: f"Until next time, {self.kernel.user}. Signing off.",
            Intent.CHITCHAT:        lambda: self._llm_chat(raw_text, lang),
        }

        handler = dispatch_map.get(intent)
        if not handler:
            return self._llm_chat(raw_text, lang)
        return handler() or "Done."

    # ─────────────────────────────────────────
    #  SELF-CORRECTION
    # ─────────────────────────────────────────

    def _self_correct(
        self,
        intent: Intent,
        entities: dict,
        raw_text: str,
        lang: str,
        error: Exception,
    ) -> str:
        """
        Intelligent recovery:
          • FileNotFoundError → trigger system-wide file search
          • PermissionError   → suggest sudo / Run as Admin
          • Other             → ask LLM to suggest fix
        """
        log.warning(f"Self-correction triggered for {intent.name}: {error}")
        engine = self._get_engine()
        err_str = str(error).lower()
        target = entities.get("target", "")

        # ── Not found ──────────────────────────
        if isinstance(error, FileNotFoundError) or "not found" in err_str or "no such file" in err_str:
            if intent == Intent.OPEN_APP:
                return (f"I couldn't find an app or folder called '{target}'. "
                        "Try its exact name, or say 'find file ...' to search your drives.")
            if target:
                log.info(f"Self-correction: searching system for '{target}'")
                results = engine.find_file(target, deep=True)
                if results and results.startswith("Found"):
                    found_path = re.search(r"› (.+)", results)
                    if found_path and intent == Intent.OPEN_FILE:
                        try:
                            engine.open_file(found_path.group(1).strip())
                        except Exception as exc:
                            log.warning(f"Retry-open failed: {exc}")
                        return f"Couldn't find it at the specified path, but I located it elsewhere:\n{results}"
                    return results
                return (
                    f"I searched the system but couldn't locate '{target}'. "
                    "Perhaps try a different name or check if the drive is connected?"
                )

        # ── PermissionError ────────────────────
        if isinstance(error, PermissionError) or "permission" in err_str or "access denied" in err_str:
            return (
                f"Access denied on '{target or 'that resource'}'. "
                "Try running AETHER as Administrator (Windows) or with sudo (Linux/macOS)."
            )

        # ── Generic — ask LLM for suggestion ──
        suggestion = self._llm_chat(
            f"The command '{raw_text}' failed with error: {error}. "
            "Suggest a brief, actionable fix in one or two sentences.",
            lang,
        )
        return f"Encountered an issue — {suggestion}"

    # ─────────────────────────────────────────
    #  LLM INTEGRATIONS  (Anthropic · OpenAI · DeepSeek)
    # ─────────────────────────────────────────

    def _provider_chain(self) -> list[tuple[str, str, str]]:
        """Ordered list of (provider, model, api_key) that have a usable key."""
        cfg = self.cfg
        keys = {
            "anthropic": (cfg.anthropic_api_key or "").strip(),
            "openai":    (cfg.openai_api_key or "").strip(),
            "deepseek":  (getattr(cfg, "deepseek_api_key", "") or "").strip(),
            "gemini":    (getattr(cfg, "gemini_api_key", "") or "").strip(),
        }

        def model_for(provider: str, requested: str) -> str:
            r = (requested or "").strip()
            if provider == "deepseek":
                return getattr(cfg, "deepseek_model", "deepseek-v4-flash") if r.lower() == "deepseek" or not r else r
            if provider == "gemini":
                return r if r.lower().startswith("gemini") else _GEMINI_DEFAULT_MODEL
            if provider == "openai":
                return r if _provider_for_model(r) == "openai" else _OPENAI_DEFAULT_MODEL
            return r if r.lower().startswith("claude") else _ANTHROPIC_DEFAULT_MODEL

        wanted: list[tuple[str, str]] = []
        for requested in (cfg.primary_model, cfg.fallback_model):
            p = _provider_for_model(requested)
            wanted.append((p, model_for(p, requested)))
        for p in ("gemini", "deepseek", "anthropic", "openai"):          # any remaining provider with a key
            wanted.append((p, model_for(p, "")))

        chain: list[tuple[str, str, str]] = []
        seen: set[str] = set()
        for provider, model in wanted:
            if provider in seen or not keys[provider]:
                continue
            seen.add(provider)
            chain.append((provider, model, keys[provider]))
        return chain

    @staticmethod
    def _raise_for_status(resp: requests.Response, label: str) -> None:
        if resp.status_code < 400:
            return
        detail = ""
        try:
            body = resp.json()
            err = body.get("error", body) if isinstance(body, dict) else body
            detail = err.get("message", "") if isinstance(err, dict) else str(err)
        except Exception:
            detail = resp.text[:200]
        raise LLMUnavailable(f"{label} HTTP {resp.status_code}: {detail[:180]}")

    @with_retry(max_attempts=2, delay=1.5, exceptions=(requests.exceptions.Timeout,
                                                        requests.exceptions.ConnectionError,
                                                        requests.exceptions.ReadTimeout))
    def _call_gemini(self, model: str, key: str, messages: list[dict], system: str) -> str:
        """Call Google's Gemini generateContent REST API."""
        contents = []

        for message in messages:
            role = message.get("role", "user")
            if role == "assistant":
                role = "model"
            else:
                role = "user"

            content = message.get("content", "")
            if not isinstance(content, str):
                content = str(content)

            if content.strip():
                contents.append({
                    "role": role,
                    "parts": [{"text": content}]
                })

        payload = {
            "contents": contents or [
                {"role": "user", "parts": [{"text": "Hello"}]}
            ],
            "generationConfig": {
                "temperature": min(2.0, max(0.0, self.cfg.temperature)),
                "maxOutputTokens": self.cfg.max_tokens,
            },
        }

        if system and system.strip():
            payload["systemInstruction"] = {
                "parts": [{"text": system}]
            }

        url = (
            "https://generativelanguage.googleapis.com/v1beta/models/"
            f"{model}:generateContent"
        )

        resp = requests.post(
            url,
            headers={
                "x-goog-api-key": key,
                "Content-Type": "application/json",
            },
            json=payload,
            timeout=self.cfg.api_timeout,
        )

        self._raise_for_status(resp, f"Gemini[{model}]")

        data = resp.json()
        candidates = data.get("candidates") or []

        if not candidates:
            feedback = data.get("promptFeedback", {})
            reason = feedback.get("blockReason", "No response candidate")
            raise LLMUnavailable(f"Gemini[{model}]: {reason}")

        parts = candidates[0].get("content", {}).get("parts", [])
        answer = "".join(
            part.get("text", "")
            for part in parts
            if isinstance(part, dict)
        )

        if not answer.strip():
            raise LLMUnavailable(f"Gemini[{model}]: empty response")

        return answer.strip()

    @with_retry(max_attempts=2, delay=1.5, exceptions=(requests.exceptions.Timeout,
                                                        requests.exceptions.ConnectionError,
                                                        requests.exceptions.ReadTimeout))
    def _call_anthropic(self, model: str, key: str, messages: list[dict], system: str) -> str:
        """Call Anthropic Claude API."""
        resp = requests.post(
            "https://api.anthropic.com/v1/messages",
            headers={
                "x-api-key":         key,
                "anthropic-version": "2023-06-01",
                "content-type":      "application/json",
            },
            json={
                "model":       model,
                "max_tokens":  self.cfg.max_tokens,
                "temperature": min(1.0, max(0.0, self.cfg.temperature)),
                "system":      system,
                "messages":    messages,
            },
            timeout=self.cfg.api_timeout,
        )
        self._raise_for_status(resp, f"Anthropic[{model}]")
        blocks = resp.json().get("content", [])
        return "".join(b.get("text", "") for b in blocks if b.get("type") == "text").strip()

    @with_retry(max_attempts=2, delay=1.5, exceptions=(requests.exceptions.Timeout,
                                                        requests.exceptions.ConnectionError,
                                                        requests.exceptions.ReadTimeout))
    def _call_openai_compatible(self, provider: str, model: str, key: str,
                                messages: list[dict], system: str) -> str:
        """Call OpenAI or DeepSeek (both speak the OpenAI chat-completions format)."""
        resp = requests.post(
            _ENDPOINTS[provider],
            headers={
                "Authorization": f"Bearer {key}",
                "Content-Type":  "application/json",
            },
            json={
                "model":       model,
                "messages":    [{"role": "system", "content": system}] + messages,
                "temperature": self.cfg.temperature,
                "max_tokens":  self.cfg.max_tokens,
            },
            timeout=self.cfg.api_timeout,
        )
        self._raise_for_status(resp, f"{provider.title()}[{model}]")
        content = resp.json()["choices"][0]["message"].get("content") or ""
        return content.strip()

    def _complete_messages(self, messages: list[dict], system: str, force: bool = False) -> str:
        """
        The ONE place that decides which brain answers (the tool pipeline above is unchanged):

          AUTO    cloud providers first; if none is configured/usable or the cloud fails, the local model.
          ONLINE  cloud providers only — the local model is never used.
          OFFLINE local model only — no cloud API call is ever made.
          off     rules only (--no-ai): raises LLMUnavailable unless force=True (connectivity probe).
        """
        mode = self.ai_mode
        if mode == "off":
            if not force:
                self._last_llm_error = "AI mode is switched off"
                raise LLMUnavailable(self._last_llm_error)
            mode = "online"                                      # a forced probe of the cloud
        if mode == "online":
            try:
                return self._complete_cloud(messages, system, force)
            except LLMUnavailable:
                self._set_route("", "", "", ok=False)
                raise
        if mode == "offline":
            return self._complete_local(messages, system)

        # AUTO
        cloud_error = ""
        if self._cloud_usable():
            try:
                return self._complete_cloud(messages, system, force)
            except LLMUnavailable as exc:
                cloud_error = str(exc)
                log.warning(f"AUTO: cloud AI failed — switching to the local model ({cloud_error[:120]})")
        else:
            cloud_error = ("no cloud AI key configured" if not self._provider_chain()
                           else "cloud providers are cooling down after recent failures")
        # "fallback" means a cloud attempt really failed (or is cooling down after a failure) — NOT merely "no key".
        return self._complete_local(messages, system, cloud_error=cloud_error, auto=True,
                                    cloud_failed=bool(self._provider_chain()))

    def _complete_local(self, messages: list[dict], system: str, cloud_error: str = "", auto: bool = False,
                        cloud_failed: bool = False) -> str:
        """Answer with the local llama.cpp model. Errors become LLMUnavailable with a clear explanation."""
        local = self._get_local()
        try:
            out = local.complete(messages, system)
        except LocalLLMError as exc:                             # includes LocalLLMUnavailable
            why = f"Local AI: {exc}"
            self._last_llm_error = (f"Cloud AI: {cloud_error}; {why}" if auto and cloud_error else why)
            self._set_route("", "", "", ok=False, fallback=auto and cloud_failed)
            raise LLMUnavailable(self._last_llm_error) from exc
        self.last_provider = f"local:{local.model_name}"
        self._last_llm_error = ""
        self._set_route("local", "local", local.model_name, ok=True, fallback=auto and cloud_failed)
        return out

    def _complete_cloud(self, messages: list[dict], system: str, force: bool = False) -> str:
        """
        Try each configured cloud provider in order; return the first non-empty reply.
        A provider that just failed is skipped for a short cool-down so a dead key or
        network doesn't stall every request (force=True ignores the cool-down).
        """
        chain = self._provider_chain()
        if not chain:
            self._last_llm_error = ("no API key found — set GEMINI_API_KEY, DEEPSEEK_API_KEY, ANTHROPIC_API_KEY "
                                    "or OPENAI_API_KEY in .env")
            raise LLMUnavailable(self._last_llm_error)

        errors: list[str] = []
        now = time.monotonic()
        for provider, model, key in chain:
            if not force and self._blocked.get(provider, 0.0) > now:
                errors.append(f"{provider}: skipped (recent failure)")
                continue
            try:
                if provider == "anthropic":
                    out = self._call_anthropic(model, key, messages, system)
                elif provider == "gemini":
                    out = self._call_gemini(model, key, messages, system)
                else:
                    out = self._call_openai_compatible(provider, model, key, messages, system)
                if out:
                    self.last_provider = f"{provider}:{model}"
                    self._last_llm_error = ""
                    self._blocked.pop(provider, None)
                    self._set_route("cloud", provider, model, ok=True)
                    return out
                errors.append(f"{provider}: empty reply")
            except LLMUnavailable as exc:                       # HTTP 4xx/5xx: auth, model name, quota…
                errors.append(f"{provider}: {exc}")
                self._blocked[provider] = time.monotonic() + 120
                log.warning(f"LLM provider failed — {provider}: {exc}")
            except Exception as exc:                            # timeouts / network
                errors.append(f"{provider}: {exc}")
                self._blocked[provider] = time.monotonic() + 20
                log.warning(f"LLM provider failed — {provider}: {exc}")
        self._last_llm_error = " | ".join(errors)
        raise LLMUnavailable(self._last_llm_error)

    def _complete(self, user_text: str, system: str) -> str:
        return self._complete_messages([{"role": "user", "content": user_text}], system)

    def check_ai(self) -> dict:
        """
        Health check of the AI brain for the CURRENT mode; publishes Events.AI_STATUS so the console and GUI
        show what is really available. OFFLINE never touches the cloud — it only starts loading the local
        model in the background. AUTO/ONLINE run a 1-word cloud probe if a key exists.
        """
        mode = self.ai_mode
        if mode in ("auto", "online") and self._provider_chain():
            try:
                self._blocked.clear()
                reply = self._complete_cloud(
                    [{"role": "user", "content": "Reply with the single word: OK"}],
                    "You are a connectivity test. Reply with exactly: OK", force=True)
                log.info(f"AI check OK — {self.last_provider} replied: {reply[:20]!r}")
            except Exception as exc:
                log.warning(f"AI check failed: {exc}")
                self.last_route = {"mode": mode, "kind": "", "ok": False, "cloud_failed": True}
        if mode in ("auto", "offline"):
            try:
                self.start_local_ai_if_needed()
            except Exception as exc:
                log.warning(f"Local AI could not be prepared: {exc}")
        snap = self.ai_status_snapshot()
        provider, _, model = self.last_provider.partition(":")
        snap["ok"] = bool(snap["ok"]) or (mode in ("auto", "offline") and snap["local_available"])
        if snap["active"] == "cloud":
            snap.update(provider=provider, model=model)
        self.last_status = snap
        self._last_status_sig = (snap["mode"], snap["line"], snap["error"])
        self.bus.publish(Events.AI_STATUS, snap)
        return snap

    def _llm_chat(self, user_text: str, lang: str = "en") -> str:
        """Send a conversational message to the LLM and return text response."""
        system = build_system_prompt(self.kernel, user_text)
        try:
            return self._complete(user_text, system)
        except Exception as exc:
            log.error(f"LLM call failed: {exc}")
            return self._offline_fallback(user_text, lang)

    @staticmethod
    def _parse_tool_call(text: str) -> Optional[dict]:
        """Extract a JSON tool call (nested braces allowed) from an LLM response."""
        decoder = json.JSONDecoder()
        for m in re.finditer(r"\{", text):
            try:
                obj, _ = decoder.raw_decode(text[m.start():])
            except json.JSONDecodeError:
                continue
            if isinstance(obj, dict) and "tool" in obj:
                return obj
        return None

    @staticmethod
    def _tool_name_to_intent(tool_name: str) -> Intent:
        mapping = {
            "open_file":         Intent.OPEN_FILE,
            "open_app":          Intent.OPEN_APP,
            "read_file":         Intent.READ_FILE,
            "find_file":         Intent.FIND_FILE,
            "advanced_search":   Intent.FIND_FILE,
            "delete_file":       Intent.DELETE_FILE,
            "create_file":       Intent.CREATE_FILE,
            "copy_file":         Intent.COPY_FILE,
            "move_file":         Intent.MOVE_FILE,
            "rename_file":       Intent.RENAME_FILE,
            "organize_folder":   Intent.ORGANIZE_FOLDER,
            "file_history":      Intent.FILE_HISTORY,
            "system_volume":     Intent.SYSTEM_VOLUME,
            "pc_health":         Intent.PC_HEALTH,
            "get_pc_health":     Intent.PC_HEALTH,
            "pc_health_history": Intent.PC_HEALTH_HISTORY,
            "search_apps":       Intent.SEARCH_APPS,
            "app_usage":         Intent.APP_USAGE,
            "running_apps_usage": Intent.APP_USAGE,
            "list_startup_apps": Intent.STARTUP_APPS,
            "favorite_apps":     Intent.FAVORITE_APPS,
            "security_scan":     Intent.SECURITY_SCAN,
            "ransomware_status": Intent.RANSOMWARE_STATUS,
            "ransomware_simulate": Intent.RANSOMWARE_SIM,
            "security_history":  Intent.SECURITY_HISTORY,
            "auto_lock":         Intent.AUTO_LOCK_CONTROL,
            "permissions_status": Intent.PERMISSIONS_STATUS,
            "audit_log":         Intent.AUDIT_LOG,
            "backup_create":     Intent.BACKUP_CREATE,
            "backup_list":       Intent.BACKUP_LIST,
            "backup_verify":     Intent.BACKUP_VERIFY,
            "backup_restore":    Intent.BACKUP_RESTORE,
            "storage_analyze":   Intent.STORAGE_ANALYZE,
            "find_large_files":  Intent.LARGE_FILES,
            "find_duplicates":   Intent.DUPLICATE_FILES,
            "cleanup_preview":   Intent.CLEANUP_PREVIEW,
            "web_search":        Intent.WEB_SEARCH,
            "open_url":          Intent.OPEN_URL,
            "play_music":        Intent.PLAY_MUSIC,
            "list_processes":    Intent.LIST_PROCESSES,
            "kill_process":      Intent.KILL_PROCESS,
            "remember_entity":   Intent.REMEMBER_FACT,
            "remember_fact":     Intent.REMEMBER_FACT,
            "add_task":          Intent.ADD_TASK,
            "complete_task":     Intent.COMPLETE_TASK,
            "add_note":          Intent.ADD_NOTE,
            "list_notes":        Intent.SHOW_NOTES,
            "add_reminder":      Intent.ADD_REMINDER,
            "list_reminders":    Intent.SHOW_REMINDERS,
            "daily_summary":     Intent.DAILY_SUMMARY,
            "explain_code":      Intent.CODING_EXPLAIN,
            "review_code":       Intent.CODING_REVIEW,
            "analyze_project":   Intent.CODING_PROJECT,
            "analyze_error":     Intent.CODING_ERROR,
            "list_directory":    Intent.LIST_DIR,
            "shutdown_computer": Intent.SYSTEM_SHUTDOWN,
            "restart_computer":  Intent.SYSTEM_RESTART,
        }
        return mapping.get(tool_name, Intent.UNKNOWN)

    @staticmethod
    def _normalise_tool_args(tool: str, args: Any) -> dict:
        """
        LLMs name tool arguments freely (path/name/query/...). Map them onto the
        entity keys that _route_to_action understands.
        """
        a = args if isinstance(args, dict) else {}

        def first(*keys: str) -> str:
            for k in keys:
                v = a.get(k)
                if v not in (None, ""):
                    return str(v)
            return ""

        ent: dict[str, Any] = {}
        if tool in ("open_file", "open_app", "read_file", "find_file", "advanced_search",
                    "delete_file", "create_file", "list_directory", "organize_folder",
                    "search_apps", "backup_create", "find_large_files", "find_duplicates",
                    "explain_code", "review_code", "complete_task"):
            ent["target"] = first("path", "name", "app", "file", "filename", "folder", "target", "query")
            if tool == "create_file":
                ent["content"] = first("content", "text")
            if tool in ("find_file", "advanced_search"):
                if first("extension", "ext"):
                    ent["extension"] = first("extension", "ext")
                if first("content_query", "content"):
                    ent["content_query"] = first("content_query", "content")
                if first("search_path", "folder", "in_folder"):
                    ent["search_path"] = first("search_path", "folder", "in_folder")
        elif tool == "backup_restore":
            ent["backup_ref"] = first("backup_id", "id", "backup", "ref") or "latest"
            if first("target_dir", "destination", "folder"):
                ent["target_dir"] = first("target_dir", "destination", "folder")
        elif tool in ("copy_file", "move_file"):
            ent["source"] = first("source", "src", "from", "path")
            ent["destination"] = first("destination", "dst", "to", "target")
        elif tool == "rename_file":
            ent["source"] = first("source", "path", "old_name")
            ent["new_name"] = first("new_name", "name", "to", "target")
        elif tool == "auto_lock":
            ent["mode"] = first("mode", "action", "state") or "status"
            for src_key, dst_key, cast in (("min_severity", "min_severity", str),
                                           ("grace_seconds", "grace_seconds", float),
                                           ("confirmations", "confirmations", int)):
                v = first(src_key)
                if v:
                    try:
                        ent[dst_key] = cast(v)
                    except (TypeError, ValueError):
                        pass
        elif tool == "add_note":
            ent["content"] = first("content", "text", "note")
        elif tool == "add_reminder":
            ent["description"] = first("description", "text", "reminder")
        elif tool == "analyze_error":
            ent["error_text"] = first("error", "traceback", "text")
        elif tool == "web_search":
            ent["query"] = first("query", "q", "text")
            eng = first("engine").lower()
            if eng in ("google", "bing", "youtube"):
                ent["engine"] = eng
        elif tool == "open_url":
            ent["url"] = first("url", "link")
        elif tool == "play_music":
            ent["target"] = first("query", "song", "name", "title", "target")
        elif tool == "kill_process":
            ent["process"] = first("name", "process", "app")
        elif tool == "system_volume":
            lvl = first("level", "volume")
            if lvl.lstrip("-").isdigit():
                ent["level"] = max(0, min(100, int(lvl)))
            if first("direction"):
                ent["direction"] = first("direction").lower()
            if a.get("mute") in (True, "true", "True", 1):
                ent["mute"] = True
            if a.get("unmute") in (True, "true", "True", 1):
                ent["unmute"] = True
        elif tool == "add_task":
            ent["task"] = first("description", "task", "text", "name")
        elif tool in ("remember_entity", "remember_fact"):
            name, value = first("name", "subject", "key"), first("value", "fact")
            if name and value:
                ent.update(subject=name, value=value, kind=first("kind") or "fact", fact=f"{name} is {value}")
            else:
                ent["fact"] = name or value
        return ent

    # ─────────────────────────────────────────
    #  OFFLINE FALLBACK
    # ─────────────────────────────────────────

    _OFFLINE_RESPONSES = {
        "en": [
            "I'm operating offline right now, but I'm still at your service for system tasks.",
            "My cloud intelligence is out of reach at the moment, but I can still manage your system.",
            "Running in offline mode. My witty remarks are stored locally; my cloud intelligence is not.",
        ],
        "ur": [
            "ابھی آف لائن ہوں، لیکن سسٹم ٹاسک کے لیے حاضر ہوں۔",
            "انٹرنیٹ نہیں ہے، لیکن میں سسٹم کو مینیج کر سکتا ہوں۔",
        ],
        "mixed": [
            "Offline hoon abhi, lekin system tasks ke liye available hoon.",
        ],
    }

    def _offline_fallback(self, text: str, lang: str) -> str:
        """Reply when the AI brain can't be used — and always say WHY."""
        import random
        responses = self._OFFLINE_RESPONSES.get(lang, self._OFFLINE_RESPONSES["en"])
        base = random.choice(responses)

        mode = self.ai_mode
        have_key = bool(self._provider_chain())
        if mode == "off":
            hint = "AI brain is switched off (rules-only mode) — choose AUTO, ONLINE or OFFLINE in the sidebar, or remove --no-ai"
        elif self._last_llm_error:
            hint = self._last_llm_error[:240]
        elif mode == "online" and not have_key:
            hint = ("ONLINE mode needs a cloud AI key — add GEMINI_API_KEY, DEEPSEEK_API_KEY, ANTHROPIC_API_KEY or "
                    "OPENAI_API_KEY to .env, or switch to OFFLINE/AUTO to use the local AI")
        elif mode == "offline":
            hint = f"OFFLINE mode — Local AI is not ready: {self._get_local().detail or 'not installed'}"
        elif mode == "auto" and not have_key:
            hint = f"no cloud AI key configured and the Local AI is not ready: {self._get_local().detail or 'not installed'}"
        else:
            return base
        return f"{base}\n[AI brain unavailable: {hint}]"

    # ─────────────────────────────────────────
    #  MEMORY / UTILITY HANDLERS
    # ─────────────────────────────────────────

    def _handle_remember(self, entities: dict, raw_text: str) -> str:
        fact    = entities.get("fact") or raw_text
        subject = entities.get("subject")
        value   = entities.get("value")
        if subject and value:
            self.memory.remember_entity(subject, entities.get("kind", "fact"), value)
            return f"Noted: {subject} → {value}."
        self.memory.remember_entity(fact[:80], "fact", fact)
        return f"Noted and committed to memory: '{fact}'"

    def _handle_recall(self, entities: dict, raw_text: str, lang: str = "en") -> str:
        query = entities.get("query", raw_text)

        hits = self.memory.search_entities(query, limit=3)
        if hits:
            lines = []
            for h in hits:
                if h["name"] == h["value"][:80].lower():          # free-form fact
                    lines.append(f"You told me: {h['value']}")
                else:
                    name = re.sub(r"^my\b", "your", h["name"], flags=re.I)
                    lines.append(f"{name[:1].upper() + name[1:]} is {h['value']}.")
            return "\n".join(lines)

        episodes = [e for e in self.memory.recall(query, limit=6)
                    if e["role"] == "user" and e["content"].strip() != raw_text.strip()]
        if episodes:
            lines = [f"• {e['content'][:120]}" for e in episodes[:3]]
            return "Here's what I remember you saying:\n" + "\n".join(lines)

        # Nothing stored — let the LLM answer normally instead of a dead end.
        return self._llm_chat(raw_text, lang)

    def _handle_add_task(self, entities: dict, raw_text: str) -> str:
        task = entities.get("task") or raw_text
        self.memory.add_task(task)
        return f"Task added: {task}"

    def _handle_show_tasks(self) -> str:
        tasks = self.memory.pending_tasks()
        if not tasks:
            return "No pending tasks. Clean slate — impressive."
        lines = [f"• {t['description']}" for t in tasks[:10]]
        return f"You have {len(tasks)} pending task(s):\n" + "\n".join(lines)

    @staticmethod
    def _handle_time(raw_text: str) -> str:
        now = datetime.now()
        wants_date = re.search(r"\b(date|day|tareekh|aaj)\b", raw_text, re.I)
        if wants_date:
            return now.strftime("Today is %A, %d %B %Y.")
        return now.strftime("It's %I:%M %p.")

    def _handle_autolock(self, engine, entities: dict) -> str:
        mode = entities.get("mode", "status")
        if mode == "enable":
            if not entities.get("_confirmed"):
                # Arming something that can lock the PC always needs an explicit "yes" (also from the AI path).
                self._pending = {"intent": Intent.AUTO_LOCK_CONTROL, "entities": {**entities, "_confirmed": True},
                                 "text": "enable auto-lock", "lang": "en", "ts": time.monotonic()}
                al = engine.autolock
                return (f"Arming Auto-Lock means AETHER may lock this PC when it sees REAL high-severity ransomware-like activity "
                        f"({al.confirmations} corroborating alert(s), {al.grace_seconds:g}s warning you can cancel with 'cancel lock'). "
                        f"You unlock with your normal Windows password. Say 'yes' to arm it or 'no' to cancel.")
            return engine.autolock.enable()
        if mode == "disable":
            return engine.autolock.disable()
        if mode == "cancel":
            msg = engine.autolock.cancel_pending()
            return msg if "cancelled" in msg else msg + " Say 'disable auto-lock' to turn Auto-Lock off completely."
        if mode == "configure":
            try:
                return engine.autolock.configure(
                    min_severity=entities.get("min_severity"),
                    grace_seconds=entities.get("grace_seconds"),
                    confirmations=entities.get("confirmations"),
                )
            except ValueError as exc:
                return f"Auto-Lock settings not changed: {exc}"
        if mode == "dry_run":
            res = engine.autolock.evaluate_and_lock("User-triggered dry-run test", severity="critical", dry_run=True)
            if res.get("would_lock"):
                return (f"Auto-Lock DRY-RUN: with your settings a real critical alert would need {res['needs_confirmations']} "
                        f"corroborating alert(s), then a {res['grace_seconds']:g}s cancellable warning, before the PC locks. "
                        f"Nothing was locked.")
            return f"Auto-Lock dry-run: nothing would happen ({res.get('reason', '')})"
        return engine.autolock.status()

    @staticmethod
    def _handle_backup_create(engine, target: str) -> str:
        resolved = engine._shortcut(target or "documents")
        src = str(resolved) if resolved and resolved.exists() else (target or str(engine._shortcut("documents")))
        manifest = engine.backup.create_backup([src], label="manual")
        return f"Backup created: {manifest['backup_id']} ({manifest['file_count']} file(s) verified with SHA-256)."

    @staticmethod
    def _handle_backup_list(engine) -> str:
        items = engine.backup.list_backups()
        if not items:
            return "No backups found in vault yet."
        lines = [f"SAVED BACKUPS ({len(items)}):"]
        for b in items[:15]:
            lines.append(f"  • {b['backup_id']} | {b['file_count']} files | {b['created_at'][:19]}")
        return "\n".join(lines)

    @staticmethod
    def _handle_backup_verify(engine) -> str:
        items = engine.backup.list_backups()
        if not items:
            return "No backups available to verify."
        latest = items[0]["backup_id"]
        res = engine.backup.verify_backup(latest)
        return (
            f"Backup verification for '{latest}': "
            f"{'PASSED' if res['valid'] else 'FAILED'} "
            f"({res['verified_files']} verified, {len(res['missing_files'])} missing, {len(res['corrupted_files'])} corrupt)."
        )

    # ── Backup restore: verify → preview → confirm → restore ──────────────

    _OVERWRITE = re.compile(r"^\W*(?:yes\W+|ok\W+)?(overwrite|replace)(?:\s+(?:them|all|existing|files))?\W*$", re.I)
    _RESTORE_CHOICE = re.compile(
        r"^\W*(?:(?:backup|number|no\.?|#)\s*)?\d{1,3}\W*$|^\W*(?:the\s+)?(latest|last|newest|recent|most recent)(?:\s+one)?\W*$|\d{8}_\d{6}", re.I)

    def _begin_restore(self, engine, entities: dict) -> str:
        """Start a restore. This NEVER restores anything by itself: it only lists/previews and asks."""
        self._restore_flow = None
        bm = engine.backup
        if not bm.list_backups():
            return "There are no backups to restore from yet. Say 'create a backup of documents' first."
        decision = engine.permissions.check("backup_restore", "")
        if not decision.allowed:
            return decision.reason
        dest_base = None
        if entities.get("target_dir"):
            dest_base = Path(str(entities["target_dir"])).expanduser()
        elif entities.get("restore_to"):
            sc = engine._shortcut(entities["restore_to"])
            if sc is None:
                return f"I don't know the folder '{entities['restore_to']}'."
            dest_base = Path(sc)
        ref = entities.get("backup_ref")
        if not ref:
            self._restore_flow = {"stage": "choose", "ts": time.monotonic(), "dest_base": dest_base}
            return (bm.format_backup_list() + "\nWhich one should I restore? Say its number (1 = newest), "
                    "or 'cancel'. I will verify it and show a preview before changing anything.")
        try:
            bid = bm.resolve_backup(str(ref))
        except ValueError as exc:
            return str(exc)
        return self._preview_restore(engine, bid, dest_base)

    def _preview_restore(self, engine, bid: str, dest_base: Optional[Path]) -> str:
        bm = engine.backup
        target_dir = ""
        if dest_base is not None:
            # restoring "somewhere else" always goes into a NEW sub-folder so nothing is clobbered
            target_dir = str(Path(dest_base) / f"AETHER_restored_{bid}")
        plan = bm.prepare_restore(bid, target_dir or None)
        if not plan["ok"]:
            self._restore_flow = None
            return plan["reason"]
        if not plan["new"] and not plan["conflicts"]:
            self._restore_flow = None
            extra = f" ({len(plan['blocked'])} blocked)" if plan["blocked"] else ""
            return f"Nothing to restore from '{bid}': its {len(plan['identical'])} file(s) are already present and identical{extra}."
        self._restore_flow = {"stage": "confirm", "ts": time.monotonic(), "backup_id": bid, "target_dir": target_dir}
        text = bm.format_restore_plan(plan)
        if plan["conflicts"] and plan["new"]:
            ask = ("Say 'yes' to restore only the new files, 'overwrite' to also replace the differing ones "
                   "(your current versions are saved to a recovery folder first), or 'no' to cancel.")
        elif plan["conflicts"]:
            ask = ("Say 'overwrite' to replace the differing files (your current versions are saved to a recovery "
                   "folder first), or 'no' to cancel.")
        else:
            ask = "Say 'yes' to restore, or 'no' to cancel."
        return f"{text}\n{ask}"

    def _handle_restore_flow(self, text: str) -> Optional[str]:
        flow = self._restore_flow
        if not flow:
            return None
        if time.monotonic() - flow["ts"] > 120:                 # expired — treat as a normal message
            self._restore_flow = None
            return None
        t = text.strip()
        if self._NO.match(t):
            self._restore_flow = None
            return "Restore cancelled. Nothing was changed."
        engine = self._get_engine()
        try:
            if flow["stage"] == "choose":
                if not self._RESTORE_CHOICE.search(t):
                    self._restore_flow = None                   # unrelated command: carry on normally
                    return None
                try:
                    bid = engine.backup.resolve_backup(t)
                except ValueError as exc:
                    flow["ts"] = time.monotonic()
                    return f"{exc} Say a number from the list, or 'cancel'."
                return self._preview_restore(engine, bid, flow.get("dest_base"))
            # stage == "confirm"
            overwrite = bool(self._OVERWRITE.match(t))
            if overwrite or self._YES.match(t):
                self._restore_flow = None
                decision = engine.permissions.check("backup_restore", flow["backup_id"])
                if not decision.allowed:
                    return decision.reason
                res = engine.backup.restore_backup_detailed(
                    flow["backup_id"], flow["target_dir"] or None, overwrite=overwrite, approved=True)
                return res["message"]
            self._restore_flow = None                           # something else: carry on normally
            return None
        except Exception as exc:                                # never leave a half-open flow behind
            self._restore_flow = None
            log.warning(f"Restore flow failed: {exc}")
            return f"The restore could not be completed: {type(exc).__name__}: {exc}. Nothing further was changed."

    # ── Help (offline, from the command registry) ──────────────────────────

    def _help_mode_line(self) -> str:
        """One truthful line about which AI brain is currently usable."""
        mode = self.ai_mode
        if mode == "off":
            return "Mode: offline rule engine (AI brain switched off)."
        try:
            has_key = bool(self._provider_chain())
        except Exception:
            has_key = False
        local = self._local_phrase(self._get_local().status()) if mode in ("auto", "offline") else ""
        if mode == "online":
            if has_key:
                return "Mode: ONLINE — AI brain on (cloud AI only); the commands below also work offline."
            return "Mode: ONLINE — no AI key configured, so only the commands below work."
        if mode == "offline":
            return f"Mode: OFFLINE — {local}; the commands below work without internet."
        if has_key:
            return "Mode: AUTO — AI brain on (cloud AI first, local AI as backup); the commands below also work offline."
        return f"Mode: AUTO — no AI key configured; {local}. The commands below work offline."

    def _handle_ai_mode(self, req: tuple) -> str:
        """'ai status' / 'set ai mode to offline' — handled locally, never by the AI."""
        action, mode = req
        if action == "set":
            try:
                m = self.set_ai_mode(str(mode))
            except ValueError as exc:
                return str(exc)
            return f"AI mode set to {m.upper()} (remembered for next time).\nStatus: {self.ai_status_snapshot()['line']}"
        snap = self.ai_status_snapshot()
        names = ", ".join(self._label(p) for p in snap["cloud_providers"]) or "no key configured"
        local = self._local_phrase({"state": snap["local_state"], "detail": snap["local_detail"]})
        return (f"AI BRAIN: {snap['line']}\n"
                f"Cloud AI : {names}\n"
                f"Local AI : {local} (model: {snap['local_model']})\n"
                "Change it with: set ai mode to auto | online | offline  (or use the selector in the sidebar).")

    def _handle_help(self, text: str) -> str:
        req = parse_help_request(text)
        category = req.category if req else None
        full = render_help(category, self._help_mode_line())
        # The screen (console/GUI) shows the full list; the voice only speaks a short summary.
        if len(self._speech_overrides) >= 8:
            self._speech_overrides.pop(next(iter(self._speech_overrides)))
        self._speech_overrides[full] = spoken_summary(category)
        return full

    def spoken_version(self, response: str) -> str:
        """Text for text-to-speech. Same as `response`, except long help lists are summarised."""
        return self._speech_overrides.pop(response, response)

    def _handle_ml_status(self) -> str:
        ml = self._get_ml()
        if ml is None:
            return "ML Intent Classifier is unavailable."
        metrics = ml.evaluate()
        return (
            "ML INTENT CLASSIFIER EVALUATION\n"
            "-------------------------------\n"
            f"Samples (Train/Test) : {metrics['total_samples']} ({metrics['train_samples']}/{metrics['test_samples']})\n"
            f"Intent Classes       : {metrics['num_classes']}\n"
            f"Test Accuracy        : {metrics['accuracy'] * 100:.1f}%\n"
            f"Macro F1             : {metrics['macro_f1'] * 100:.1f}%\n"
            f"Unknown Rejection    : {metrics['unknown_rejection_rate'] * 100:.1f}%\n"
            f"Confidence Threshold : {metrics['confidence_threshold']}"
        )


# ─────────────────────────────────────────────
#  MODULE SELF-TEST
# ─────────────────────────────────────────────

if __name__ == "__main__":
    from core import AetherKernel
    kernel = AetherKernel()
    brain  = AetherBrain(kernel)

    tests = [
        "Open the Downloads folder",
        "Search Google for latest AI news",
        "Set volume to 50",
        "Remember that my birthday is on July 15",
        "What is my birthday?",
        "Hello AETHER",
        "dhundo meri file notes.txt",
        "open chrome",
        "show my tasks",
        "close notepad",
        "what time is it",
    ]

    for t in tests:
        lang = detect_language(t)
        intent, conf = classify_intent_local(t)
        ents = extract_entities(t, intent)
        print(f"\nInput   : {t}")
        print(f"Language: {lang} | Intent: {intent.name} ({conf:.0%})")
        print(f"Entities: {ents}")

    print("\nProvider chain:", [(p, m) for p, m, _ in brain._provider_chain()] or "none (offline)")
