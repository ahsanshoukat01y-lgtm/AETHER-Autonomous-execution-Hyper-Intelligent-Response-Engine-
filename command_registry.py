"""
AETHER command registry — the single source of truth for the offline `help` command.

Every entry names a REAL intent of the offline rule engine (brain.py), one example phrase that
the rule engine really routes to that intent, and a short description. The test-suite
(tests/test_help_commands.py) cross-checks this file against brain.py, so help can never list a
command that does not work, and a new command cannot be added to brain.py without being listed here.

This module is deliberately free of imports from brain.py (no circular imports) and does no I/O.
Pure data + text rendering + recognising "help"-style requests.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Optional


@dataclass(frozen=True)
class Command:
    intent: str               # name of brain.Intent
    example: str              # a phrase the offline rule engine routes to `intent`
    what: str                 # what it does (kept factual and short)
    confirm: bool = False     # AETHER asks you to confirm before doing it (== brain._CONFIRM_INTENTS)
    online: bool = False      # needs internet (== the online flag in brain's rule table)


@dataclass(frozen=True)
class Category:
    key: str
    title: str
    keywords: tuple[str, ...]  # words that select this section: "help backup"
    commands: tuple[Command, ...]


CATEGORIES: tuple[Category, ...] = (
    Category("basics", "BASICS", ("basics", "basic", "general", "conversation", "time"), (
        Command("HELP", "help", "show this list; say 'help backup' (or files, apps, security...) for one section"),
        Command("TELL_TIME", "what time is it", "tell the current time and date"),
        Command("GREETING", "hello", "greet you"),
        Command("FAREWELL", "goodbye", "close AETHER (also: exit, quit)"),
        Command("ML_STATUS", "ml status", "status of the local intent classifier"),
        Command("AI_MODE_CONTROL", "set ai mode to offline",
                "show ('ai status') or change the AI brain: AUTO (cloud first, local backup), ONLINE (cloud only) or OFFLINE (local only); remembered after restart"),
    )),
    Category("files", "FILES & FOLDERS", ("files", "file", "folders", "folder", "file management"), (
        Command("OPEN_FILE", "open my downloads folder", "open a file, folder or drive"),
        Command("READ_FILE", "read notes.txt", "show the contents of a file"),
        Command("FIND_FILE", "find file report.pdf", "search for files by name, type or content"),
        Command("LIST_DIR", "list files in downloads", "list what is inside a folder"),
        Command("CREATE_FILE", "create file notes.txt", "create a new file or folder"),
        Command("COPY_FILE", "copy report.pdf to desktop", "copy a file to another folder"),
        Command("MOVE_FILE", "move report.pdf to documents", "move a file", confirm=True),
        Command("RENAME_FILE", "rename old.txt to new.txt", "rename a file or folder", confirm=True),
        Command("DELETE_FILE", "delete file old.txt", "delete a file or folder", confirm=True),
        Command("ORGANIZE_FOLDER", "organize my downloads folder", "sort a folder's files into category sub-folders (Documents, Images, Audio…)", confirm=True),
        Command("FILE_HISTORY", "file operation history", "show recent file operations"),
    )),
    Category("system", "SYSTEM & APPS", ("system", "apps", "app", "applications", "pc", "computer", "processes",
                                         "volume", "health", "power"), (
        Command("OPEN_APP", "open chrome", "launch an application"),
        Command("SYSTEM_VOLUME", "volume up", "change or mute the volume (also: set volume to 40)"),
        Command("PC_HEALTH", "check my pc health", "CPU, memory, disk, uptime and battery report"),
        Command("PC_HEALTH_HISTORY", "pc health history", "show earlier health readings"),
        Command("LIST_PROCESSES", "show running processes", "list running processes"),
        Command("KILL_PROCESS", "close notepad", "close a running program"),
        Command("SEARCH_APPS", "list installed apps", "search the installed applications"),
        Command("APP_USAGE", "top apps", "show which apps use the most resources"),
        Command("STARTUP_APPS", "show startup apps", "list programs that start with Windows"),
        Command("FAVORITE_APPS", "show favorite apps", "show your favourite applications"),
        Command("SYSTEM_SHUTDOWN", "shut down the computer", "shut the PC down", confirm=True),
        Command("SYSTEM_RESTART", "restart the computer", "restart the PC", confirm=True),
    )),
    Category("security", "SECURITY", ("security", "ransomware", "autolock", "auto-lock", "lock", "permissions",
                                     "audit", "protection"), (
        Command("SECURITY_SCAN", "run security scan", "run the Security Guard scan"),
        Command("SECURITY_HISTORY", "security history", "show recent security events"),
        Command("RANSOMWARE_STATUS", "ransomware status", "show ransomware-monitor status"),
        Command("RANSOMWARE_SIM", "run ransomware simulation", "harmless detection test in a temporary sandbox, clearly labelled SIMULATION"),
        Command("AUTO_LOCK_CONTROL", "auto lock status", "check or configure Auto-Lock (off by default; enabling asks you to confirm; 'cancel lock' aborts a pending lock)"),
        Command("PERMISSIONS_STATUS", "show permissions", "show permission policies and protected folders"),
        Command("AUDIT_LOG", "show audit log", "show the audit trail of sensitive actions"),
    )),
    Category("backup", "BACKUP & RESTORE", ("backup", "backups", "restore", "recovery"), (
        Command("BACKUP_CREATE", "create a backup of documents", "back up a folder (or a path in quotes) with SHA-256 checks"),
        Command("BACKUP_LIST", "show my backups", "list saved backups"),
        Command("BACKUP_VERIFY", "verify backup", "check a backup's integrity"),
        Command("BACKUP_RESTORE", "restore a backup", "verifies the backup, previews the changes, and only restores after you confirm"),
    )),
    Category("storage", "STORAGE", ("storage", "disk", "space", "cleanup", "duplicates", "large"), (
        Command("STORAGE_ANALYZE", "analyze disk storage", "disk usage report"),
        Command("LARGE_FILES", "find large files", "list the biggest files"),
        Command("DUPLICATE_FILES", "find duplicate files", "find duplicate files (reports only, deletes nothing)"),
        Command("CLEANUP_PREVIEW", "preview temp file cleanup", "preview temporary files (preview only, deletes nothing)"),
    )),
    Category("productivity", "PRODUCTIVITY", ("productivity", "tasks", "task", "notes", "note", "reminders",
                                              "reminder", "todo", "routine", "routines", "summary"), (
        Command("ADD_TASK", "add task buy milk", "add a task"),
        Command("SHOW_TASKS", "show my tasks", "list your tasks"),
        Command("COMPLETE_TASK", "complete task buy milk", "mark a task as done"),
        Command("ADD_NOTE", "add note call the bank", "save a note"),
        Command("SHOW_NOTES", "show my notes", "list your notes"),
        Command("ADD_REMINDER", "remind me to call mom", "add a reminder"),
        Command("SHOW_REMINDERS", "show my reminders", "list your reminders"),
        Command("DAILY_SUMMARY", "daily summary", "summary of your pending tasks, reminders, recent notes and saved facts"),
        Command("RUN_ROUTINE", "run morning routine", "run a routine stored in AETHER's memory (answers 'not found' if none is saved; there is no command to create routines yet)"),
    )),
    Category("coding", "CODING ASSISTANT", ("coding", "code", "programming", "developer"), (
        Command("CODING_EXPLAIN", "explain file main.py", "explain a code file"),
        Command("CODING_REVIEW", "review code main.py", "review a code file and suggest improvements"),
        Command("CODING_PROJECT", "analyze project", "overview of a code project"),
        Command("CODING_ERROR", "explain this error", "help understand an error or traceback"),
    )),
    Category("web", "WEB & MEDIA", ("web", "internet", "browser", "online", "music", "youtube", "search"), (
        Command("OPEN_URL", "open www.youtube.com", "open a website"),
        Command("WEB_SEARCH", "google weather in lahore", "search the web (start with 'google' or 'look up'; 'search ...' means a file search)", online=True),
        Command("PLAY_MUSIC", "play some music", "play music from the web", online=True),
    )),
    Category("memory", "MEMORY", ("memory", "remember", "recall", "facts"), (
        Command("REMEMBER_FACT", "remember that my locker number is 42", "store a fact in memory"),
        Command("RECALL_FACT", "what is my locker number", "recall something you told me"),
    )),
)

# Intents that have an offline handler/rule but are intentionally NOT listed, with the reason.
# (UNKNOWN is the fallback marker; CHITCHAT only works through the AI brain.)
REGISTRY_EXCLUSIONS: dict[str, str] = {
    "UNKNOWN": "fallback marker, not a command",
    "CHITCHAT": "free conversation; handled by the AI brain only",
}


def all_commands() -> list[Command]:
    return [c for cat in CATEGORIES for c in cat.commands]


def find_category(word: str) -> Optional[Category]:
    w = re.sub(r"\s+", " ", (word or "").strip().lower())
    for cat in CATEGORIES:
        if w == cat.key or w in cat.keywords:
            return cat
    return None


# ───────────────────────── recognising help requests ─────────────────────────

_FILLER = re.compile(r"^(?:please|pls|kindly|hey|hi|ok|okay|aether|can you|could you|would you|will you)[,\s]+", re.I)


def normalise(text: str) -> str:
    t = (text or "").replace("’", "'").replace("‘", "'").strip().lower()
    t = re.sub(r"[\s.!?؟۔,;:]+$", "", t)
    t = re.sub(r"\s+", " ", t)
    while True:
        stripped = _FILLER.sub("", t, count=1)
        if stripped == t:
            break
        t = stripped
    t = re.sub(r"[\s,]+(?:please|pls)$", "", t)
    return t.strip()


_VERB = r"(?:show|list|display|view|see|give|tell|print|get|open)"
_DET = r"(?:(?:the|a|an|all|my|your|every|any|me)\s+)*"
_ADJ = r"(?:(?:available|supported|possible|valid|full|complete|basic|main|useful|usable)\s+)*"
_NOUN = r"(?:commands?|command\s+list|list\s+of\s+commands|commands\s+list|features|capabilities|abilities)"
_TAIL = (r"(?:\s+(?:list|available|you\s+(?:have|support|understand|know|offer)"
         r"|i\s+can\s+(?:use|say|try)|that\s+(?:you|i)\s+(?:support|understand|can\s+(?:use|say))))*")

_GENERAL = [
    # "help", "help me", "i need help", "show help", "help menu"…
    r"/?help(?:\s+(?:me|please|menu|topics|screen|page|commands?))?",
    r"\?",
    r"(?:i\s+)?need\s+help",
    r"(?:get|give\s+me|show(?:\s+me)?|display|open)\s+(?:some\s+)?help",
    r"(?:command|commands)\s+help",
    # "show available commands", "list all commands", "available commands", "commands"…
    rf"{_VERB}\s+{_DET}{_ADJ}{_NOUN}{_TAIL}",
    rf"{_DET}{_ADJ}{_NOUN}{_TAIL}",
    # questions
    r"what\s+(?:are\s+)?(?:the\s+|all\s+|your\s+|available\s+|supported\s+|possible\s+)*(?:commands?|features|capabilities|abilities)"
    r"(?:\s+(?:are\s+)?(?:available|supported|there|do\s+you\s+(?:have|support|understand|know|offer)|can\s+you\s+(?:do|understand|handle)|can\s+i\s+(?:use|say)))*",
    r"what\s+(?:all\s+)?(?:commands?|features|capabilities)\s+(?:are\s+(?:available|supported)|do\s+you\s+(?:have|support|understand|know|offer)|can\s+you\s+(?:do|understand|handle)|can\s+i\s+(?:use|say))",
    r"(?:tell\s+me\s+|show\s+me\s+|explain\s+)?what\s+(?:all\s+)?(?:can|could)\s+you\s+(?:do|help(?:\s+me)?\s+with)(?:\s+for\s+me)?",
    r"(?:tell\s+me\s+|show\s+me\s+|explain\s+)what\s+you\s+(?:can|could)\s+do(?:\s+for\s+me)?",
    r"what\s+(?:do|can)\s+you\s+(?:support|understand)",
    r"what\s+(?:are\s+)?you\s+(?:capable\s+of|able\s+to\s+do)",
    r"what\s+(?:can|should)\s+i\s+(?:say|ask|tell|try|type)(?:\s+(?:you|aether|to\s+you))?",
    r"what\s+can\s+i\s+do\s+with\s+(?:you|aether|this)",
    r"how\s+(?:do|can|should)\s+i\s+use\s+(?:you|this|aether|it)",
    r"how\s+to\s+use\s+(?:you|this|aether)",
    r"which\s+commands\s+(?:do\s+you\s+(?:support|understand)|can\s+you\s+(?:do|understand)|are\s+(?:available|supported))",
    r"do\s+you\s+have\s+(?:a\s+)?(?:list\s+of\s+)?(?:commands|help)",
    # Roman Urdu
    r"(?:mujhe\s+)?(?:madad|help)(?:\s+(?:karo|kijiye|kijye|chahiye|chahye|do|dijiye))?",
    r"(?:commands?|command\s+list|features?)\s+(?:dikhao|dikhaao|dikhaiye|dikha\s+do|batao|bataiye|bata\s+do)",
    r"(?:tum|aap|app)?\s*kya(?:\s+kya)?\s+kar\s+sakte\s+(?:ho|hain|hai)",
    r"(?:kon|kaun)\s+(?:kon|kaun)\s+se\s+commands?\s+(?:hain|hai)",
    # Urdu script
    r"(?:مجھے\s+)?(?:مدد|ہیلپ)(?:\s+(?:کرو|کریں|چاہیے|چاہئے))?",
    r"کمانڈز\s+(?:دکھاؤ|دکھائیں|بتاؤ|بتائیں)",
    r"(?:تم|آپ)\s+کیا\s+(?:کیا\s+)?کر\s+سکت[ےی]\s+(?:ہو|ہیں)",
]

_TOPIC_WORDS = sorted({w for c in CATEGORIES for w in c.keywords}, key=len, reverse=True)
_TOPIC = r"(?P<topic>" + "|".join(re.escape(w) for w in _TOPIC_WORDS) + r")"
_TOPIC_FORMS = [
    rf"(?:help|commands?)\s+(?:me\s+)?(?:with\s+|on\s+|for\s+|about\s+)?(?:the\s+)?{_TOPIC}(?:\s+commands?)?",
    rf"(?:show|list|display)\s+(?:me\s+)?(?:the\s+|all\s+|available\s+)*{_TOPIC}\s+(?:commands?|help)",
    rf"what\s+{_TOPIC}\s+commands\s+(?:are\s+there|do\s+you\s+have|can\s+i\s+use|are\s+available)",
    rf"{_TOPIC}\s+(?:commands|help)",
]

_GENERAL_RE = re.compile(r"^(?:" + "|".join(f"(?:{p})" for p in _GENERAL) + r")$", re.I)
_TOPIC_RES = [re.compile(rf"^{p}$", re.I) for p in _TOPIC_FORMS]


@dataclass(frozen=True)
class HelpRequest:
    category: Optional[str] = None      # a Category.key, or None for the full list


def parse_help_request(text: str) -> Optional[HelpRequest]:
    """
    Return a HelpRequest if the WHOLE message is a request for help / the command list, else None.
    Deliberately strict: 'help me write a poem' or 'show me the files' are NOT help requests,
    so they keep going to the AI brain / the other rules.
    """
    if (text or "").strip() in ("?", "؟"):                 # a lone question mark means "help"
        return HelpRequest(None)
    t = normalise(text)
    if not t or len(t) > 80:
        return None
    for rx in _TOPIC_RES:
        m = rx.match(t)
        if m:
            cat = find_category(m.group("topic"))
            if cat is not None:
                return HelpRequest(cat.key)
    if _GENERAL_RE.match(t):
        return HelpRequest(None)
    return None


# One compiled regex for brain.py's rule table (matches exactly what parse_help_request accepts).
class _HelpRegex:
    """Duck-typed stand-in for a compiled regex: .search(text) is truthy only for real help requests."""
    pattern = "<help request — see command_registry.parse_help_request>"

    @staticmethod
    def search(text: str):
        return True if parse_help_request(text) is not None else None


HELP_RULE = _HelpRegex()


# ───────────────────────── rendering ─────────────────────────

def _line(c: Command) -> str:
    tags = []
    if c.confirm:
        tags.append("asks to confirm first")
    if c.online:
        tags.append("needs internet")
    suffix = f"  [{'; '.join(tags)}]" if tags else ""
    return f"  • \"{c.example}\" — {c.what}{suffix}"


def render_help(category_key: Optional[str] = None, mode_line: str = "") -> str:
    """Full on-screen help (console and GUI). Lists only registry commands."""
    cats = [c for c in CATEGORIES if category_key in (None, c.key)]
    out: list[str] = []
    if category_key is None:
        out.append("AETHER — COMMANDS I CAN RUN RIGHT NOW")
    else:
        out.append(f"AETHER — {cats[0].title} COMMANDS")
    if mode_line:
        out.append(mode_line)
    out.append("Commands marked [needs internet] need a connection; the rest work offline, with no API key.")
    out.append("")
    for cat in cats:
        if category_key is None:                       # a single-section page already has its title in the header
            out.append(cat.title)
        out.extend(_line(c) for c in cat.commands)
        out.append("")
    out.append("The quoted phrases are examples; replace the file, folder, app or task names with your own.")
    if category_key is None:
        keys = ", ".join(c.key for c in CATEGORIES if c.key != "basics")
        out.append(f"Say 'help <topic>' to see one section: {keys}.")
        out.append("Some commands also understand Roman Urdu / Urdu phrases; English is the most complete.")
    else:
        out.append("Say 'help' to see every section.")
    return "\n".join(out)


def spoken_summary(category_key: Optional[str] = None) -> str:
    """Short text for text-to-speech: reading the whole list aloud would be unusable."""
    if category_key is not None:
        cat = next(c for c in CATEGORIES if c.key == category_key)
        return f"Here are the {cat.title.lower()} commands. The full list is on your screen."
    return ("I can manage files and apps, check your PC's health, run security checks, create and restore "
            "backups, analyse storage, keep tasks and notes, and help with code. "
            "The full list of commands is on your screen. Say help, then a topic like backup, for one section.")
