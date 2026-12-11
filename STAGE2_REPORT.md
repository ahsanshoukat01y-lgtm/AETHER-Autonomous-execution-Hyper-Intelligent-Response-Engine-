# AETHER v2.1 — Stage 2 Report (Integration, Security & Reliability)

Built on the Stage 1 project. Tested on **Linux, Python 3.12.3** — *not* on Windows 11. Every result below is from that Linux
run unless it says otherwise. The Windows checks you still need to do are listed in section 8.

## 1. Test results (actually executed)

| Suite | Result |
|---|---|
| Full suite: `python -m unittest discover -s tests` | **104 tests: 103 passed, 0 failed, 1 skipped** |
| Stage 1 tests (30) | all still pass |
| New Stage 2 tests (`tests/test_stage2_integration.py`) | 74 pass |
| Skipped | `test_gui_startup_and_clean_close` — needs customtkinter (**run it on Windows**) |
| Real-app end-to-end run (`main.py --text --no-gui --no-ai`, scratch copy) | backup by path → damage → restore via conversation → simulation → exit: all correct, clean shutdown, no database warning |
| Mutation check | 15 distinct deliberate breakages of safety features (skip integrity check, ignore corroboration, simulation can lock, …); **all 15 caught** by the tests (2 were missed at first, which led to extra tests) |
| Real `data/` and `logs/` after the full suite | **byte-identical** to before (verified with SHA-256 fingerprints) |

## 2. What was done, per objective

### A. Backup & Restore — complete (Linux-verified)
`brain.py` no longer returns a placeholder. Saying *"restore a backup"* starts a real conversation:
**list → choose → verify integrity → preview → confirm → restore.**

* Nothing is changed until you say **yes** (restore new files only) or **overwrite** (also replace differing files). **no** cancels.
* Existing files that differ are **kept by default**. With *overwrite*, your current file is first copied to `<vault>/_recovery/<time>_<backup>/` with a `recovery.json` map.
* The backup's SHA-256 integrity is verified **before** the preview and again **at restore time**; a corrupt backup is refused.
* Manifest paths are validated: `..`, absolute paths, drive letters and a tampered `source_root` are refused (tested; nothing is ever written outside the destination).
* Each file is written to a temp name, hash-checked, then moved into place. Protected folders are blocked. The `backup_restore` policy (`deny`) is honoured.
* "restore latest backup **to desktop**" restores into a new `AETHER_restored_<id>` sub-folder, leaving originals alone.
* The result message states exact counts (restored / replaced / skipped / blocked / failed) and says "WITH ERRORS" if anything failed.
* The AI tool `backup_restore` exists but **only starts this flow**; it can never restore by itself.
* Also fixed: a backup of a folder that contains the vault no longer backs up the vault into itself; restore phrases such as "restore my latest backup" were previously caught by the *list* rule.

### B. Security Guard ↔ Auto-Lock — complete (controlled tests, fake lock function)
Real ransomware alerts now reach `AutoLockManager` through the event bus (started at app startup; Auto-Lock stays **OFF** by default).
A lock happens only if **all** hold: Auto-Lock enabled by you · alert is **real** (never a simulation) · severity ≥ your threshold ·
`auto_lock` policy is not `deny` · **2 different alerts** within 120 s (one false positive can never lock) · a **20 s warning** passes
without you saying **"cancel lock"** · cooldown (300 s) · no kill-switch file.
Settings are yours: *"set auto lock grace to 30 seconds"*, *"set auto lock threshold to critical"*, *"…confirmations to 3"*; *"auto lock status"*,
*"test auto lock dry run"* (never locks), *"cancel lock"*, *"disable auto lock"*. **Enabling always needs a yes**, even if the AI asks for it.
Emergency recovery: *cancel lock*, *disable auto lock*, closing AETHER (cancels any pending lock), or create an empty file
`data\AUTOLOCK_DISABLED` to block locking from outside the app. Locking only calls Windows *LockWorkStation*; you unlock with your normal password.

### C. Ransomware simulation safety — complete (Linux-verified)
* The simulation only runs in a **validated sandbox**: inside the system temp folder, name `aether_sim*/sim_*/sandbox*`, not a symlink, not protected, and empty or containing only the simulation's own files. Anything else raises an error and **touches nothing** (tested with a folder holding a "thesis" file).
* It now uses a **private detector**, so the live detector's events, alerts, watch folders, allowlist, quarantine and settings are never touched.
* Its alerts are labelled **`[SIMULATION]`**, carry `source="simulation"`, are shown as "SIMULATION (not a real alert)" in the console and GUI, are logged under a separate audit category, and **can never trigger Auto-Lock**.
* Cleanup removes only the files the simulation created; the sandbox is removed with `rmdir` (never `rmtree`).
* Detection thresholds and behaviour are unchanged (tested: a real alert is still `source="real"`).
* Quarantine now refuses protected paths.

### D. Permissions consistency — complete (Linux-verified)
`get_permissions(kernel)` gives **one shared manager** per kernel; ActionEngine, Storage, Backup, Coding, App and Auto-Lock all use it. Separate instances on the same
policy file also stay in sync (the file's modification time is checked), so a change made anywhere is seen everywhere. Existing settings are preserved on reload.

### E. Watchdog / database — fixed (Linux-verified)
**Cause:** when shutdown was requested, the watchdog's 60-second wait ended immediately, and it then did one more database query while shutdown was closing the database.
**Fix:** the watchdog now stops as soon as shutdown is requested; shutdown waits (max 3 s each) for the watchdog and any in-flight command before closing the database;
`MemoryManager.is_closed` was added. Measured: database calls after shutdown request went from **1 to 0**.

### F. Test isolation — complete (Linux-verified)
`tests/_isolation.py` sends `data/` and `logs/` to a temp folder for the whole test run (new optional env vars `AETHER_DATA_DIR` / `AETHER_LOG_DIR`; unset = behaviour unchanged).
No more `code_rollbacks/*.bak`, no empty `quarantine/`, no memory.db or log changes. The temp folder deletes itself.

## 3. Files

**Modified (15):** `actions.py`, `app_manager.py`, `backup_manager.py`, `brain.py`, `coding_assistant.py`, `core.py`, `interface.py`, `main.py`, `permissions.py`,
`security.py`, `storage_manager.py`, and tests `test_integration_and_security.py`, `test_stage1_regressions.py`, `test_unit_core_and_brain.py`, `test_unit_subsystems.py`
(tests: only one added import line each, for isolation). CRLF/LF line endings preserved per file.
**New (3):** `tests/_isolation.py`, `tests/test_stage2_integration.py`, `STAGE2_REPORT.md`.
**Backups created:** `backups/stage2_20261203_160123/` — 15 pre-change copies, each verified byte-identical to the Stage 1 original.
**Not touched:** `.env`, `data/memory.db`, `data/preferences.json`, logs, older backups, patch scripts, audio, `voice.py`, `env_loader.py`, `README.md`, `requirements.txt` (no new dependencies).

## 4. Extra bugs found by running the real app (and fixed)
* "run/start **ransomware simulation**" was being treated as *open an app*; the rule only matched the literal word "test". Fixed.
* "create a backup of **/some/path**" ignored the path and looked for "documents". Explicit paths now work (quote paths that contain spaces).

## 5. Features still incomplete / not done
* **No one-command "undo restore".** The originals are saved safely in `_recovery`, but you must copy them back by hand.
* **Ransomware monitoring only starts if watch folders are configured**, and there is no voice/text command to add one yet. Real folder-watching with real alerts is untested on Windows.
* **No user command to quarantine real files** (only the simulation uses quarantine).
* **GUI:** no new buttons; the new features are text/voice commands. The GUI label for simulated alerts is a syntax-checked edit that was **not run**.
* `backup "<path>"` without a verb like create/make, and unquoted paths containing spaces, are not recognised.
* New commands have only a few Roman-Urdu/Urdu phrasings (e.g. "backup restore karo"); the ML intent dataset was not extended.
* The AI-provider path for the new tools was unit-tested but never run against a live model (no API key).
* Scheduled backups, App Manager, Storage cleanup, Productivity and Coding Assistant were not re-audited in Stage 2 (only their permission wiring changed).

## 6. Known issues / notes
* Importing `core` creates an empty log file for today (existing behaviour).
* Auto-Lock "dry run" says what *would* happen; it does not run the grace timer.

## 7. How to test on Windows 11 (Python 3.12.9, Miniconda)
1. Extract `AETHER_SYSTEM_v2.1_stage2.zip` into a **new** folder. Copy your real `.env` into `AETHER_SYSTEM\`. Do **not** overwrite your working copy.
2. `cd` to `AETHER_SYSTEM`, activate your environment, `pip install -r requirements.txt`.
3. `python -m unittest discover -s tests -v` — expect **104 tests, OK, 0 skipped** (the GUI test should now run). Send me any failure text.
4. `python main.py --text --no-ai` and try, in order: `create a backup of "C:\Users\<you>\Desktop\test_folder"` (make a small test folder first) → edit a file, delete another →
   `restore a backup` → `1` → read the preview → `no` (nothing changes) → repeat and say `yes`, then `overwrite` → check `data\backups_vault\_recovery`.
5. `run ransomware simulation` (check the `[SIMULATION]` label and that `%TEMP%\aether_sim_*` is gone afterwards) · `auto lock status` · `enable auto lock` → `no` ·
   `set auto lock grace to 30 seconds` · `test auto lock dry run` · `cancel lock` · `analyze disk storage` · `check my pc health`.
6. `python main.py` (GUI + voice): confirm startup, speech, the Urdu voice, and a clean exit; the console should show **no** "closed database" message.
7. Confirm your real `data\` and `logs\` were not changed by step 3 (no new `code_rollbacks\*.bak`, no new `quarantine\` folder).

## 8. Windows-specific items NOT verified
GUI + voice startup/shutdown (and the skipped GUI test) · real `LockWorkStation` (tests used a fake lock function) · sandbox validation with Windows short (8.3) temp paths ·
replacing a file that another program has open during restore · symlink/junction handling (the symlink test skips without privileges) · `C:\Windows` protection on a real
system · live folder monitoring · deletion of the temp test folder (log files are now closed first, but unverified) · PC health, process and app features.

## 9. Status
Stage 2 acceptance criteria — backup/preview/safe restore, Auto-Lock in controlled tests, sandbox-restricted labelled simulation, consistent permissions, watchdog fix,
isolated tests, Stage 1 tests passing: **met on Linux. GUI/voice and Windows behaviour remain to be confirmed by you (section 7).**
