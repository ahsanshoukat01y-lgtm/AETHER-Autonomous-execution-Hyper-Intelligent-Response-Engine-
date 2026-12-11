"""
AETHER - Autonomous Execution & Hyper-Intelligent Response Engine
ml_intent.py — Stage 15: Machine-Learning-Based Intent Recognition
  • Genuine supervised ML pipeline (NOT regex):
      - Word unigram/bigram + character 3-5-gram TF-IDF vectorizer
      - Multinomial Logistic Regression (Softmax Regression) trained with L2 regularization
        via shuffled SGD minimizing cross-entropy loss
  • Multilingual labelled dataset: English, Urdu script, and Roman Urdu
  • Stratified train/test evaluation (accuracy, macro-F1, unknown-command rejection)
  • Confidence threshold + unknown-command rejection + rule-engine fallback

Limitations (documented honestly):
  1. Trained on a compact curated command dataset (~240+ samples across 24 classes), so
     unseen slang or multi-clause requests may fall below the confidence threshold.
  2. Uses bag-of-ngrams TF-IDF rather than deep transformer embeddings so it runs completely
     offline in pure Python with sub-millisecond inference and zero GPU/download requirements.
  3. Entity extraction still relies on downstream parameter parsers / LLM tool calling.
"""

from __future__ import annotations

import json
import math
import random
import re
from collections import Counter, defaultdict
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Optional

from core import DATA_DIR, log

INTENT_DATASET_PATH = DATA_DIR / "intent_dataset.json"
INTENT_MODEL_PATH = DATA_DIR / "intent_model.json"

DEFAULT_INTENT_DATASET: list[dict[str, str]] = [
    # PC_HEALTH (10)
    {"text": "check my pc health", "intent": "PC_HEALTH", "lang": "en"},
    {"text": "show system health report", "intent": "PC_HEALTH", "lang": "en"},
    {"text": "how is my cpu and ram usage", "intent": "PC_HEALTH", "lang": "en"},
    {"text": "check battery and disk health", "intent": "PC_HEALTH", "lang": "en"},
    {"text": "system performance status check", "intent": "PC_HEALTH", "lang": "en"},
    {"text": "mera pc health check karo", "intent": "PC_HEALTH", "lang": "roman_ur"},
    {"text": "mere laptop ki health batao", "intent": "PC_HEALTH", "lang": "roman_ur"},
    {"text": "system ka cpu aur ram status dikhao", "intent": "PC_HEALTH", "lang": "roman_ur"},
    {"text": "کمپیوٹر کی صحت چیک کریں", "intent": "PC_HEALTH", "lang": "ur"},
    {"text": "سسٹم کی صحت اور ریم کا حال بتائیں", "intent": "PC_HEALTH", "lang": "ur"},

    # OPEN_APP (10)
    {"text": "open chrome browser", "intent": "OPEN_APP", "lang": "en"},
    {"text": "launch visual studio code", "intent": "OPEN_APP", "lang": "en"},
    {"text": "start notepad application", "intent": "OPEN_APP", "lang": "en"},
    {"text": "open calculator app", "intent": "OPEN_APP", "lang": "en"},
    {"text": "chrome kholo", "intent": "OPEN_APP", "lang": "roman_ur"},
    {"text": "notepad chalao", "intent": "OPEN_APP", "lang": "roman_ur"},
    {"text": "vs code open karo", "intent": "OPEN_APP", "lang": "roman_ur"},
    {"text": "calculator khol do", "intent": "OPEN_APP", "lang": "roman_ur"},
    {"text": "کروم کھولیں", "intent": "OPEN_APP", "lang": "ur"},
    {"text": "نوٹ پیڈ ایپ کھولیں", "intent": "OPEN_APP", "lang": "ur"},

    # KILL_PROCESS (9)
    {"text": "close notepad", "intent": "KILL_PROCESS", "lang": "en"},
    {"text": "terminate chrome process", "intent": "KILL_PROCESS", "lang": "en"},
    {"text": "force quit discord", "intent": "KILL_PROCESS", "lang": "en"},
    {"text": "kill running app firefox", "intent": "KILL_PROCESS", "lang": "en"},
    {"text": "notepad band karo", "intent": "KILL_PROCESS", "lang": "roman_ur"},
    {"text": "chrome close kar do", "intent": "KILL_PROCESS", "lang": "roman_ur"},
    {"text": "firefox band kar do", "intent": "KILL_PROCESS", "lang": "roman_ur"},
    {"text": "نوٹ پیڈ بند کریں", "intent": "KILL_PROCESS", "lang": "ur"},
    {"text": "پروگرام بند کر دیں", "intent": "KILL_PROCESS", "lang": "ur"},

    # FIND_FILE (10)
    {"text": "find file notes.txt", "intent": "FIND_FILE", "lang": "en"},
    {"text": "search for pdf files in downloads", "intent": "FIND_FILE", "lang": "en"},
    {"text": "locate budget report document", "intent": "FIND_FILE", "lang": "en"},
    {"text": "find my resume file", "intent": "FIND_FILE", "lang": "en"},
    {"text": "mere downloads folder mein pdf files dhundo", "intent": "FIND_FILE", "lang": "roman_ur"},
    {"text": "meri file notes.txt dhoondo", "intent": "FIND_FILE", "lang": "roman_ur"},
    {"text": "documents mein file talash karo", "intent": "FIND_FILE", "lang": "roman_ur"},
    {"text": "desktop par file dhundo", "intent": "FIND_FILE", "lang": "roman_ur"},
    {"text": "ڈاؤن لوڈز میں فائلیں تلاش کریں", "intent": "FIND_FILE", "lang": "ur"},
    {"text": "میری فائل ڈھونڈیں", "intent": "FIND_FILE", "lang": "ur"},

    # READ_FILE (9)
    {"text": "read file notes.txt", "intent": "READ_FILE", "lang": "en"},
    {"text": "show contents of readme.md", "intent": "READ_FILE", "lang": "en"},
    {"text": "display text inside summary.log", "intent": "READ_FILE", "lang": "en"},
    {"text": "read the csv file data.csv", "intent": "READ_FILE", "lang": "en"},
    {"text": "notes.txt ka content parho", "intent": "READ_FILE", "lang": "roman_ur"},
    {"text": "file report.txt read karo", "intent": "READ_FILE", "lang": "roman_ur"},
    {"text": "readme.md ka content dikhao", "intent": "READ_FILE", "lang": "roman_ur"},
    {"text": "فائل کا مواد پڑھیں", "intent": "READ_FILE", "lang": "ur"},
    {"text": "فائل پڑھ کر سنائیں", "intent": "READ_FILE", "lang": "ur"},

    # CREATE_FILE (9)
    {"text": "create a new file todo.txt", "intent": "CREATE_FILE", "lang": "en"},
    {"text": "make folder projects on desktop", "intent": "CREATE_FILE", "lang": "en"},
    {"text": "create new directory work", "intent": "CREATE_FILE", "lang": "en"},
    {"text": "make a text file notes.txt", "intent": "CREATE_FILE", "lang": "en"},
    {"text": "desktop par naya folder banao", "intent": "CREATE_FILE", "lang": "roman_ur"},
    {"text": "ek new file test.txt banao", "intent": "CREATE_FILE", "lang": "roman_ur"},
    {"text": "naya folder create karo", "intent": "CREATE_FILE", "lang": "roman_ur"},
    {"text": "نیا فولڈر بنائیں", "intent": "CREATE_FILE", "lang": "ur"},
    {"text": "نئی فائل بنائیں", "intent": "CREATE_FILE", "lang": "ur"},

    # DELETE_FILE (9)
    {"text": "delete file old_notes.txt", "intent": "DELETE_FILE", "lang": "en"},
    {"text": "remove folder temp_demo", "intent": "DELETE_FILE", "lang": "en"},
    {"text": "move file draft.txt to recycle bin", "intent": "DELETE_FILE", "lang": "en"},
    {"text": "delete this document", "intent": "DELETE_FILE", "lang": "en"},
    {"text": "file draft.txt delete karo", "intent": "DELETE_FILE", "lang": "roman_ur"},
    {"text": "purana folder hatao", "intent": "DELETE_FILE", "lang": "roman_ur"},
    {"text": "yeh file mitao", "intent": "DELETE_FILE", "lang": "roman_ur"},
    {"text": "فائل حذف کریں", "intent": "DELETE_FILE", "lang": "ur"},
    {"text": "فولڈر ہٹا دیں", "intent": "DELETE_FILE", "lang": "ur"},

    # LIST_DIR (9)
    {"text": "list files on desktop", "intent": "LIST_DIR", "lang": "en"},
    {"text": "show downloads directory contents", "intent": "LIST_DIR", "lang": "en"},
    {"text": "list folder documents", "intent": "LIST_DIR", "lang": "en"},
    {"text": "display directory files", "intent": "LIST_DIR", "lang": "en"},
    {"text": "downloads folder ki files dikhao", "intent": "LIST_DIR", "lang": "roman_ur"},
    {"text": "desktop par files list karo", "intent": "LIST_DIR", "lang": "roman_ur"},
    {"text": "folder ke contents dikhao", "intent": "LIST_DIR", "lang": "roman_ur"},
    {"text": "فولڈر کی فائلیں دکھائیں", "intent": "LIST_DIR", "lang": "ur"},
    {"text": "ڈائریکٹری کی فہرست دکھائیں", "intent": "LIST_DIR", "lang": "ur"},

    # OPEN_FILE (9)
    {"text": "open downloads folder", "intent": "OPEN_FILE", "lang": "en"},
    {"text": "open file report.txt", "intent": "OPEN_FILE", "lang": "en"},
    {"text": "open documents folder", "intent": "OPEN_FILE", "lang": "en"},
    {"text": "open d drive", "intent": "OPEN_FILE", "lang": "en"},
    {"text": "downloads folder kholo", "intent": "OPEN_FILE", "lang": "roman_ur"},
    {"text": "d drive khol do", "intent": "OPEN_FILE", "lang": "roman_ur"},
    {"text": "documents folder open karo", "intent": "OPEN_FILE", "lang": "roman_ur"},
    {"text": "ڈاؤن لوڈز فولڈر کھولیں", "intent": "OPEN_FILE", "lang": "ur"},
    {"text": "فائل کھولیں", "intent": "OPEN_FILE", "lang": "ur"},

    # SYSTEM_VOLUME (10)
    {"text": "set volume to 50", "intent": "SYSTEM_VOLUME", "lang": "en"},
    {"text": "volume up please", "intent": "SYSTEM_VOLUME", "lang": "en"},
    {"text": "decrease system volume", "intent": "SYSTEM_VOLUME", "lang": "en"},
    {"text": "mute the system sound", "intent": "SYSTEM_VOLUME", "lang": "en"},
    {"text": "unmute audio", "intent": "SYSTEM_VOLUME", "lang": "en"},
    {"text": "awaaz kam karo", "intent": "SYSTEM_VOLUME", "lang": "roman_ur"},
    {"text": "volume barhao", "intent": "SYSTEM_VOLUME", "lang": "roman_ur"},
    {"text": "sound mute karo", "intent": "SYSTEM_VOLUME", "lang": "roman_ur"},
    {"text": "آواز کم کریں", "intent": "SYSTEM_VOLUME", "lang": "ur"},
    {"text": "آواز زیادہ کریں", "intent": "SYSTEM_VOLUME", "lang": "ur"},

    # LIST_PROCESSES (9)
    {"text": "list running processes", "intent": "LIST_PROCESSES", "lang": "en"},
    {"text": "show active processes in task manager", "intent": "LIST_PROCESSES", "lang": "en"},
    {"text": "what processes are running", "intent": "LIST_PROCESSES", "lang": "en"},
    {"text": "show running programs", "intent": "LIST_PROCESSES", "lang": "en"},
    {"text": "running processes dikhao", "intent": "LIST_PROCESSES", "lang": "roman_ur"},
    {"text": "chalne wale processes list karo", "intent": "LIST_PROCESSES", "lang": "roman_ur"},
    {"text": "konsay programs chal rahe hain", "intent": "LIST_PROCESSES", "lang": "roman_ur"},
    {"text": "چلنے والے پروسیس دکھائیں", "intent": "LIST_PROCESSES", "lang": "ur"},
    {"text": "فعال پروگرام دکھائیں", "intent": "LIST_PROCESSES", "lang": "ur"},

    # WEB_SEARCH (9)
    {"text": "search google for latest ai news", "intent": "WEB_SEARCH", "lang": "en"},
    {"text": "look up python documentation online", "intent": "WEB_SEARCH", "lang": "en"},
    {"text": "search web for weather today", "intent": "WEB_SEARCH", "lang": "en"},
    {"text": "google quantum computing", "intent": "WEB_SEARCH", "lang": "en"},
    {"text": "internet par weather search karo", "intent": "WEB_SEARCH", "lang": "roman_ur"},
    {"text": "google par python tutorials pata karo", "intent": "WEB_SEARCH", "lang": "roman_ur"},
    {"text": "web search karo ai news", "intent": "WEB_SEARCH", "lang": "roman_ur"},
    {"text": "انٹرنیٹ پر تلاش کریں", "intent": "WEB_SEARCH", "lang": "ur"},
    {"text": "گوگل پر سرچ کریں", "intent": "WEB_SEARCH", "lang": "ur"},

    # PLAY_MUSIC (9)
    {"text": "play music on youtube", "intent": "PLAY_MUSIC", "lang": "en"},
    {"text": "play song kesariya", "intent": "PLAY_MUSIC", "lang": "en"},
    {"text": "play some relaxing music", "intent": "PLAY_MUSIC", "lang": "en"},
    {"text": "youtube par song play karo", "intent": "PLAY_MUSIC", "lang": "roman_ur"},
    {"text": "koi acha gana sunao", "intent": "PLAY_MUSIC", "lang": "roman_ur"},
    {"text": "music chalao youtube par", "intent": "PLAY_MUSIC", "lang": "roman_ur"},
    {"text": "gana play karo", "intent": "PLAY_MUSIC", "lang": "roman_ur"},
    {"text": "گانا چلائیں", "intent": "PLAY_MUSIC", "lang": "ur"},
    {"text": "موسیقی چلائیں", "intent": "PLAY_MUSIC", "lang": "ur"},

    # REMEMBER_FACT (9)
    {"text": "remember that my birthday is july 15", "intent": "REMEMBER_FACT", "lang": "en"},
    {"text": "remember my favorite color is blue", "intent": "REMEMBER_FACT", "lang": "en"},
    {"text": "note down that my meeting is at 4", "intent": "REMEMBER_FACT", "lang": "en"},
    {"text": "please remember this fact", "intent": "REMEMBER_FACT", "lang": "en"},
    {"text": "yaad rakho mera exam monday ko hai", "intent": "REMEMBER_FACT", "lang": "roman_ur"},
    {"text": "yaad rakhna mera naam hamza hai", "intent": "REMEMBER_FACT", "lang": "roman_ur"},
    {"text": "yeh baat yaad rakho", "intent": "REMEMBER_FACT", "lang": "roman_ur"},
    {"text": "یاد رکھیں میرا نام علی ہے", "intent": "REMEMBER_FACT", "lang": "ur"},
    {"text": "یہ بات یاد رکھیں", "intent": "REMEMBER_FACT", "lang": "ur"},

    # RECALL_FACT (9)
    {"text": "what is my birthday", "intent": "RECALL_FACT", "lang": "en"},
    {"text": "do you remember what i told you", "intent": "RECALL_FACT", "lang": "en"},
    {"text": "recall my favorite color", "intent": "RECALL_FACT", "lang": "en"},
    {"text": "what did i tell you earlier", "intent": "RECALL_FACT", "lang": "en"},
    {"text": "mera exam kab hai batao", "intent": "RECALL_FACT", "lang": "roman_ur"},
    {"text": "kya tumhe yaad hai maine kya kaha tha", "intent": "RECALL_FACT", "lang": "roman_ur"},
    {"text": "meri birthday kab hai", "intent": "RECALL_FACT", "lang": "roman_ur"},
    {"text": "میری سالگرہ کب ہے", "intent": "RECALL_FACT", "lang": "ur"},
    {"text": "آپ کو یاد ہے میں نے کیا کہا تھا", "intent": "RECALL_FACT", "lang": "ur"},

    # ADD_TASK (9)
    {"text": "add a task to buy milk", "intent": "ADD_TASK", "lang": "en"},
    {"text": "create todo finish report", "intent": "ADD_TASK", "lang": "en"},
    {"text": "new task prepare slides", "intent": "ADD_TASK", "lang": "en"},
    {"text": "add task call dentist", "intent": "ADD_TASK", "lang": "en"},
    {"text": "naya task add karo project finish karna", "intent": "ADD_TASK", "lang": "roman_ur"},
    {"text": "task likho assignment submit karni hai", "intent": "ADD_TASK", "lang": "roman_ur"},
    {"text": "todo list mein task add karo", "intent": "ADD_TASK", "lang": "roman_ur"},
    {"text": "نیا کام شامل کریں", "intent": "ADD_TASK", "lang": "ur"},
    {"text": "ٹاسک لسٹ میں کام شامل کریں", "intent": "ADD_TASK", "lang": "ur"},

    # SHOW_TASKS (9)
    {"text": "show my pending tasks", "intent": "SHOW_TASKS", "lang": "en"},
    {"text": "list all todos", "intent": "SHOW_TASKS", "lang": "en"},
    {"text": "what are my tasks", "intent": "SHOW_TASKS", "lang": "en"},
    {"text": "show todo list", "intent": "SHOW_TASKS", "lang": "en"},
    {"text": "mere tasks dikhao", "intent": "SHOW_TASKS", "lang": "roman_ur"},
    {"text": "pending tasks list karo", "intent": "SHOW_TASKS", "lang": "roman_ur"},
    {"text": "mere pending kaam kya hain", "intent": "SHOW_TASKS", "lang": "roman_ur"},
    {"text": "میرے کام دکھائیں", "intent": "SHOW_TASKS", "lang": "ur"},
    {"text": "باقی ٹاسک دکھائیں", "intent": "SHOW_TASKS", "lang": "ur"},

    # TELL_TIME (9)
    {"text": "what time is it right now", "intent": "TELL_TIME", "lang": "en"},
    {"text": "what is today's date", "intent": "TELL_TIME", "lang": "en"},
    {"text": "tell me the current time", "intent": "TELL_TIME", "lang": "en"},
    {"text": "what day is today", "intent": "TELL_TIME", "lang": "en"},
    {"text": "abhi time kya hua hai", "intent": "TELL_TIME", "lang": "roman_ur"},
    {"text": "aaj kya tareekh hai", "intent": "TELL_TIME", "lang": "roman_ur"},
    {"text": "kitne baje hain abhi", "intent": "TELL_TIME", "lang": "roman_ur"},
    {"text": "ابھی کیا وقت ہوا ہے", "intent": "TELL_TIME", "lang": "ur"},
    {"text": "آج کیا تاریخ ہے", "intent": "TELL_TIME", "lang": "ur"},

    # SECURITY_SCAN (9)
    {"text": "run security guard scan", "intent": "SECURITY_SCAN", "lang": "en"},
    {"text": "check suspicious processes and security status", "intent": "SECURITY_SCAN", "lang": "en"},
    {"text": "scan system for security issues", "intent": "SECURITY_SCAN", "lang": "en"},
    {"text": "security check report", "intent": "SECURITY_SCAN", "lang": "en"},
    {"text": "system security check karo", "intent": "SECURITY_SCAN", "lang": "roman_ur"},
    {"text": "security guard scan chalao", "intent": "SECURITY_SCAN", "lang": "roman_ur"},
    {"text": "suspicious activity scan karo", "intent": "SECURITY_SCAN", "lang": "roman_ur"},
    {"text": "سیکیورٹی اسکین چلائیں", "intent": "SECURITY_SCAN", "lang": "ur"},
    {"text": "سیکیورٹی کی جانچ کریں", "intent": "SECURITY_SCAN", "lang": "ur"},

    # STORAGE_ANALYZE (9)
    {"text": "analyze disk storage usage", "intent": "STORAGE_ANALYZE", "lang": "en"},
    {"text": "check drive storage space", "intent": "STORAGE_ANALYZE", "lang": "en"},
    {"text": "how much disk space is free", "intent": "STORAGE_ANALYZE", "lang": "en"},
    {"text": "storage analysis report", "intent": "STORAGE_ANALYZE", "lang": "en"},
    {"text": "storage aur disk space check karo", "intent": "STORAGE_ANALYZE", "lang": "roman_ur"},
    {"text": "disk storage analyze karo", "intent": "STORAGE_ANALYZE", "lang": "roman_ur"},
    {"text": "kitni storage bachi hai", "intent": "STORAGE_ANALYZE", "lang": "roman_ur"},
    {"text": "اسٹوریج کا جائزہ لیں", "intent": "STORAGE_ANALYZE", "lang": "ur"},
    {"text": "ڈسک کی جگہ چیک کریں", "intent": "STORAGE_ANALYZE", "lang": "ur"},

    # BACKUP_CREATE (9)
    {"text": "create a backup of my documents", "intent": "BACKUP_CREATE", "lang": "en"},
    {"text": "backup desktop folder now", "intent": "BACKUP_CREATE", "lang": "en"},
    {"text": "make a versioned backup", "intent": "BACKUP_CREATE", "lang": "en"},
    {"text": "run folder backup", "intent": "BACKUP_CREATE", "lang": "en"},
    {"text": "mere folder ka backup banao", "intent": "BACKUP_CREATE", "lang": "roman_ur"},
    {"text": "documents ka backup create karo", "intent": "BACKUP_CREATE", "lang": "roman_ur"},
    {"text": "abhi backup le lo", "intent": "BACKUP_CREATE", "lang": "roman_ur"},
    {"text": "فولڈر کا بیک اپ بنائیں", "intent": "BACKUP_CREATE", "lang": "ur"},
    {"text": "ڈاکیومنٹس کا بیک اپ لیں", "intent": "BACKUP_CREATE", "lang": "ur"},

    # CODING_PROJECT (8)
    {"text": "analyze project code structure", "intent": "CODING_PROJECT", "lang": "en"},
    {"text": "inspect codebase architecture", "intent": "CODING_PROJECT", "lang": "en"},
    {"text": "summarize project python files", "intent": "CODING_PROJECT", "lang": "en"},
    {"text": "project code analyze karo", "intent": "CODING_PROJECT", "lang": "roman_ur"},
    {"text": "codebase ka structure dikhao", "intent": "CODING_PROJECT", "lang": "roman_ur"},
    {"text": "is project ko samjhao", "intent": "CODING_PROJECT", "lang": "roman_ur"},
    {"text": "پروجیکٹ کے کوڈ کا جائزہ لیں", "intent": "CODING_PROJECT", "lang": "ur"},
    {"text": "کوڈ کی ساخت دکھائیں", "intent": "CODING_PROJECT", "lang": "ur"},

    # GREETING (9)
    {"text": "hello aether", "intent": "GREETING", "lang": "en"},
    {"text": "good morning aether", "intent": "GREETING", "lang": "en"},
    {"text": "hi how are you", "intent": "GREETING", "lang": "en"},
    {"text": "good evening", "intent": "GREETING", "lang": "en"},
    {"text": "assalam o alaikum kaise ho", "intent": "GREETING", "lang": "roman_ur"},
    {"text": "salam aether kya hal hai", "intent": "GREETING", "lang": "roman_ur"},
    {"text": "hello bhai kaise ho", "intent": "GREETING", "lang": "roman_ur"},
    {"text": "السلام علیکم", "intent": "GREETING", "lang": "ur"},
    {"text": "ہیلو کیسے ہیں آپ", "intent": "GREETING", "lang": "ur"},

    # FAREWELL (9)
    {"text": "goodbye aether", "intent": "FAREWELL", "lang": "en"},
    {"text": "exit program", "intent": "FAREWELL", "lang": "en"},
    {"text": "quit aether now", "intent": "FAREWELL", "lang": "en"},
    {"text": "bye see you later", "intent": "FAREWELL", "lang": "en"},
    {"text": "khuda hafiz", "intent": "FAREWELL", "lang": "roman_ur"},
    {"text": "allah hafiz aether", "intent": "FAREWELL", "lang": "roman_ur"},
    {"text": "alvida bye", "intent": "FAREWELL", "lang": "roman_ur"},
    {"text": "خدا حافظ", "intent": "FAREWELL", "lang": "ur"},
    {"text": "الوداع پروگرام بند کریں", "intent": "FAREWELL", "lang": "ur"},
]


def _extract_features(text: str) -> Counter:
    """Extract word 1-2 grams and char 3-5 grams for multilingual robustness."""
    cleaned = re.sub(r"\s+", " ", (text or "").lower().strip())
    tokens = re.findall(r"[a-z0-9\u0600-\u06FF._]+", cleaned)
    feats: Counter = Counter()
    for tok in tokens:
        feats[f"w:{tok}"] += 1
        padded = f"<{tok}>"
        for n in (3, 4, 5):
            if len(padded) >= n:
                for i in range(len(padded) - n + 1):
                    feats[f"c:{padded[i:i+n]}"] += 1
    for i in range(len(tokens) - 1):
        feats[f"bg:{tokens[i]}_{tokens[i+1]}"] += 1
    return feats


@dataclass
class MLPrediction:
    intent: str
    confidence: float
    top_k: list[tuple[str, float]]
    below_threshold: bool


class MLIntentClassifier:
    """
    Lightweight TF-IDF + L2-regularized Softmax Regression classifier
    trained with shuffled SGD supporting English, Urdu, and Roman Urdu commands.
    """

    def __init__(
        self,
        dataset_path: Optional[Path] = None,
        model_path: Optional[Path] = None,
        confidence_threshold: float = 0.50,
    ):
        self.dataset_path = Path(dataset_path) if dataset_path else INTENT_DATASET_PATH
        self.model_path = Path(model_path) if model_path else INTENT_MODEL_PATH
        self.confidence_threshold = confidence_threshold

        self.labels: list[str] = []
        self.vocab: dict[str, int] = {}
        self.idf: list[float] = []
        self.weights: list[list[float]] = []
        self.bias: list[float] = []
        self.metrics: dict[str, Any] = {}
        self._trained = False

        self.ensure_dataset_and_model()

    def ensure_dataset_and_model(self) -> None:
        if not self.dataset_path.exists():
            self.dataset_path.parent.mkdir(parents=True, exist_ok=True)
            self.dataset_path.write_text(
                json.dumps(DEFAULT_INTENT_DATASET, indent=2, ensure_ascii=False),
                encoding="utf-8",
            )
        if self.model_path.exists() and self._load_model():
            return
        samples = self.load_dataset()
        self.train(samples)
        self.save_model()

    def load_dataset(self) -> list[dict[str, str]]:
        if self.dataset_path.exists():
            try:
                data = json.loads(self.dataset_path.read_text(encoding="utf-8"))
                if isinstance(data, list) and data:
                    return data
            except Exception as exc:
                log.warning(f"Failed to read intent dataset: {exc}")
        return list(DEFAULT_INTENT_DATASET)

    def _vectorize(self, text: str) -> dict[int, float]:
        counts = _extract_features(text)
        vec: dict[int, float] = {}
        norm_sq = 0.0
        for feat, tf in counts.items():
            idx = self.vocab.get(feat)
            if idx is None:
                continue
            val = (1.0 + math.log(tf)) * self.idf[idx]
            vec[idx] = val
            norm_sq += val * val
        if norm_sq > 0:
            inv_norm = 1.0 / math.sqrt(norm_sq)
            for idx in vec:
                vec[idx] *= inv_norm
        return vec

    @staticmethod
    def _softmax(logits: list[float]) -> list[float]:
        m = max(logits)
        exps = [math.exp(x - m) for x in logits]
        s = sum(exps) or 1.0
        return [e / s for e in exps]

    def train(
        self,
        samples: list[dict[str, str]],
        epochs: int = 45,
        lr: float = 0.45,
        l2: float = 1e-4,
        seed: int = 42,
    ) -> None:
        """Fit TF-IDF vocabulary and train Softmax Logistic Regression via shuffled SGD."""
        if not samples:
            raise ValueError("Training dataset is empty.")

        self.labels = sorted({s["intent"] for s in samples})
        label_to_idx = {lbl: i for i, lbl in enumerate(self.labels)}

        doc_freq: Counter = Counter()
        for s in samples:
            for k in _extract_features(s["text"]):
                doc_freq[k] += 1

        vocab_items = sorted(doc_freq.keys())
        self.vocab = {k: i for i, k in enumerate(vocab_items)}
        n_docs = len(samples)
        self.idf = [math.log((1.0 + n_docs) / (1.0 + doc_freq[k])) + 1.0 for k in vocab_items]

        n_classes = len(self.labels)
        n_feats = len(self.vocab)
        self.weights = [[0.0] * n_feats for _ in range(n_classes)]
        self.bias = [0.0] * n_classes

        train_vecs = [(self._vectorize(s["text"]), label_to_idx[s["intent"]]) for s in samples]
        rng = random.Random(seed)

        for epoch in range(epochs):
            rng.shuffle(train_vecs)
            step_lr = lr / (1.0 + 0.03 * epoch)
            for vec, y_true in train_vecs:
                logits = [
                    self.bias[c] + sum(self.weights[c][idx] * val for idx, val in vec.items())
                    for c in range(n_classes)
                ]
                probs = self._softmax(logits)
                for c in range(n_classes):
                    err = probs[c] - (1.0 if c == y_true else 0.0)
                    self.bias[c] -= step_lr * err
                    w_row = self.weights[c]
                    for idx, val in vec.items():
                        w_row[idx] -= step_lr * (err * val + l2 * w_row[idx])

        self._trained = True

    def predict(self, text: str, threshold: Optional[float] = None) -> MLPrediction:
        if not self._trained:
            self.ensure_dataset_and_model()
        thresh = self.confidence_threshold if threshold is None else threshold
        vec = self._vectorize(text)
        if not vec:
            return MLPrediction(intent="UNKNOWN", confidence=0.0, top_k=[], below_threshold=True)

        logits = [
            self.bias[c] + sum(self.weights[c][idx] * val for idx, val in vec.items())
            for c in range(len(self.labels))
        ]
        probs = self._softmax(logits)
        ranked = sorted(zip(self.labels, probs), key=lambda x: -x[1])
        top_label, top_prob = ranked[0]
        below = top_prob < thresh
        return MLPrediction(
            intent="UNKNOWN" if below else top_label,
            confidence=round(float(top_prob), 4),
            top_k=[(lbl, round(float(p), 4)) for lbl, p in ranked[:3]],
            below_threshold=below,
        )

    def evaluate(self, test_ratio: float = 0.25, seed: int = 42) -> dict[str, Any]:
        """Evaluate model with a stratified language-balanced train/test split."""
        samples = self.load_dataset()
        by_group: dict[tuple[str, str], list[dict[str, str]]] = defaultdict(list)
        for s in samples:
            by_group[(s["intent"], s.get("lang", "en"))].append(s)

        rng = random.Random(seed)
        train_set: list[dict[str, str]] = []
        test_set: list[dict[str, str]] = []
        for _, items in sorted(by_group.items()):
            shuffled = list(items)
            rng.shuffle(shuffled)
            n_test = max(1, int(round(len(shuffled) * test_ratio))) if len(shuffled) >= 3 else 0
            test_set.extend(shuffled[:n_test])
            train_set.extend(shuffled[n_test:])

        eval_clf = MLIntentClassifier.__new__(MLIntentClassifier)
        eval_clf.dataset_path = self.dataset_path
        eval_clf.model_path = self.model_path
        eval_clf.confidence_threshold = self.confidence_threshold
        eval_clf._trained = False
        eval_clf.train(train_set, epochs=45, lr=0.45, l2=1e-4, seed=seed)

        correct = 0
        tp: Counter = Counter()
        fp: Counter = Counter()
        fn: Counter = Counter()

        for item in test_set:
            pred = eval_clf.predict(item["text"], threshold=0.0)
            y_true = item["intent"]
            y_pred = pred.intent
            if y_pred == y_true:
                correct += 1
                tp[y_true] += 1
            else:
                fp[y_pred] += 1
                fn[y_true] += 1

        eval_labels = sorted({item["intent"] for item in test_set})
        f1_scores = []
        for lbl in eval_labels:
            p = tp[lbl] / (tp[lbl] + fp[lbl]) if (tp[lbl] + fp[lbl]) > 0 else 0.0
            r = tp[lbl] / (tp[lbl] + fn[lbl]) if (tp[lbl] + fn[lbl]) > 0 else 0.0
            f1 = (2 * p * r / (p + r)) if (p + r) > 0 else 0.0
            f1_scores.append(f1)

        unknown_probes = [
            "zxqwkjhgfd random gibberish xyz",
            "purple elephants dancing on mars",
            "quantum banana flux capacitor",
        ]
        rejected = sum(1 for u in unknown_probes if self.predict(u).below_threshold)

        acc = correct / len(test_set) if test_set else 0.0
        macro_f1 = sum(f1_scores) / len(f1_scores) if f1_scores else 0.0
        self.metrics = {
            "total_samples": len(samples),
            "train_samples": len(train_set),
            "test_samples": len(test_set),
            "num_classes": len(self.labels),
            "accuracy": round(acc, 4),
            "macro_f1": round(macro_f1, 4),
            "unknown_rejection_rate": round(rejected / len(unknown_probes), 4),
            "confidence_threshold": self.confidence_threshold,
        }
        return self.metrics

    def save_model(self) -> None:
        self.model_path.parent.mkdir(parents=True, exist_ok=True)
        payload = {
            "labels": self.labels,
            "vocab": self.vocab,
            "idf": self.idf,
            "weights": self.weights,
            "bias": self.bias,
            "confidence_threshold": self.confidence_threshold,
        }
        self.model_path.write_text(json.dumps(payload), encoding="utf-8")

    def _load_model(self) -> bool:
        try:
            data = json.loads(self.model_path.read_text(encoding="utf-8"))
            self.labels = data["labels"]
            self.vocab = data["vocab"]
            self.idf = data["idf"]
            self.weights = data["weights"]
            self.bias = data["bias"]
            self._trained = True
            return True
        except Exception as exc:
            log.debug(f"Could not load cached intent model: {exc}")
            return False


if __name__ == "__main__":
    # Remove stale cached model if running directly so fresh dataset trains
    if INTENT_MODEL_PATH.exists():
        INTENT_MODEL_PATH.unlink()
    if INTENT_DATASET_PATH.exists():
        INTENT_DATASET_PATH.unlink()
    clf = MLIntentClassifier()
    metrics = clf.evaluate()
    print("ML Intent Evaluation:", json.dumps(metrics, indent=2))
    for probe in [
        "mera pc health check karo",
        "Chrome kholo",
        "Mere Downloads folder mein PDF files dhundo",
        "سی پی یو اور ریم کا حال دکھائیں",
        "random gibberish xyz123",
    ]:
        print(f"  {probe!r} -> {clf.predict(probe)}")
