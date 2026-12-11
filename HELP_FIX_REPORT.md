# AETHER v2.1 — Offline `help` / `show available commands` fix

Tested on **Linux, Python 3.12.3**. **Not tested on Windows 11** (see "Still to verify on Windows").

## Cause
1. **No help command existed at all.** There was no help intent, rule, or command list anywhere (`brain.py`, `main.py`, `interface.py`, README).
   So `help` matched nothing and fell to `_offline_fallback`, which prints "AI brain unavailable".
2. Even with an API key, `process()` sends **every** message to the cloud AI first (the rule engine is only a fallback),
   so help would have cost a cloud call and failed whenever the AI was unreachable.

## Fix
* **`command_registry.py` (new)** — the command registry the brief assumed existed. 61 commands in 10 sections: each has an intent name,
  an example phrase, a factual description, and flags for "asks to confirm" / "needs internet". Descriptions were checked against the real handlers
  (e.g. cleanup is preview-only; routines cannot be created by command, so that is stated).
* **Help recognition** is a *strict whole-message* match (English, Roman Urdu, Urdu script): `help`, `show available commands`, `list commands`,
  `what can you do`, `commands`, `help backup`, `madad karo`, `?` … Look-alikes such as `help me write a poem`, `open help.txt`, `I need help with my resume`
  are deliberately **not** treated as help.
* **`brain.py`** — new `Intent.HELP` + rule (so the offline engine knows it), and a local intercept in `process()` that runs **before** the AI step,
  after confirmations. Help never calls the cloud and never needs a key. Everything else still goes to the AI first, exactly as before.
  The reply includes one truthful line about the current mode (AI off / no key / AI on).
* **Voice/GUI:** the console and GUI show the full list (the normal reply event). Text-to-speech speaks a short summary instead of reading ~60 lines aloud
  (`Brain.spoken_version()`, used in `main._brain_task`). Every other reply is spoken exactly as before.
* **Safety:** saying `help` while a delete/move/restore confirmation is waiting cancels that confirmation, so a later "yes" cannot trigger it (tested).

## Keeping help honest
`tests/test_help_commands.py` fails if: a listed example does not route to its intent; a rule-engine command is missing from the registry;
a confirm/internet flag disagrees with `brain.py`; a listed intent has no handler. So a new command cannot be added without appearing in help.

## Files
Modified: `brain.py`, `main.py`. New: `command_registry.py`, `tests/test_help_commands.py`, `HELP_FIX_REPORT.md`.
Backups: `backups/help_fix_20261207_040627/` (`brain.py`, `main.py` — byte-identical to the previous version).
Not touched: `.env`, `data/`, `logs/`, API configuration, security checks, all other modules.

## Test results (Linux)
Full suite `python -m unittest discover -s tests`: **135 tests, 134 passed, 0 failed, 1 skipped** (GUI test: customtkinter missing).
New: 31 help tests. Before this change: 104 tests. Mutation check: 10 deliberate breakages (remove the pre-AI intercept, drop a rule, mislabel a command,
over-greedy matching, speak the full list …) — all caught (2 were missed at first; one was a weak test that was strengthened, one a bad mutation).
Real-app run (`main.py --text --no-gui --no-ai`): `help`, `show available commands`, `help backup` return the list; no "AI brain unavailable".
Your real `data/` and `logs/` were byte-identical before and after the full suite.

## Limitations
* The help **text is English** even when you ask in Roman Urdu/Urdu (the phrases are recognised; only the reply is English).
* Offline, **"search … for X" is always a file search** (existing rule order). Only `google …` / `look up …` search the web; help says so. Not changed here.
* **Routines**: `run morning routine` says "not found" unless a routine was saved; there is no command to create one yet (help says this).
* When the AI is on, only whole-message help requests are intercepted; "how do I back up my files?" still goes to the AI.
* `help <unknown topic>` is not treated as help (it follows the normal path). Sections: files, system, security, backup, storage, productivity, coding, web, memory, basics.
* The help reply is stored in conversation memory like any reply (about 5 KB).
* The ML intent dataset was not extended (the rules catch help first).
* Adding `Intent.HELP` renumbers later enum members; nothing in the project uses the numeric values.

## Still to verify on Windows
GUI display of the long list (same event as other replies, but not run) · real text-to-speech reading the short summary (tested with a fake voice) ·
`python main.py` start-up with a real `.env` and key (that `help` really avoids the cloud is tested with a mocked AI, not a live provider).

## How to test on Windows
1. Extract the new zip to a **new** folder, copy your `.env` in, `python -m unittest discover -s tests -v` (expect 135 tests OK, 0 skipped on Windows).
2. `python main.py --text --no-ai`: type `help`, `show available commands`, `what can you do`, `help backup`, `madad karo`.
3. `python main.py` (GUI + voice) with no key: type `help` — the full list appears; the voice says a short summary.
4. Try `help me write a poem` — it must NOT show the list.
