# AETHER v2.1 — Stage 1 Report (Audit & Stabilization)

Date: 2026-12-03 · Environment: **Linux, Python 3.12.3** (not Windows 11).
Optional packages NOT installed there: customtkinter/tkinter, SpeechRecognition, pyaudio, edge-tts, pygame, pytest.
Tests were run with `python -m unittest discover -s tests` (the test files are `unittest`-based; pytest runs them identically).

## Test results (actually executed)

| Run | Result |
|---|---|
| Baseline, untouched code | 18 tests: **13 passed, 4 failed, 1 skipped** (same four failures you reported) |
| After Stage 1 fixes | 30 tests: **29 passed, 0 failed, 1 skipped** |

The 1 skip is `test_gui_startup_and_clean_close` (customtkinter missing) — **it still needs a Windows run.**
The 12 new regression tests were also run against the original code and **fail there (17 failing checks)**, proving they guard the bugs.
`data/memory.db` and `.env` were verified byte-identical before/after a full test run on a pristine copy.

## The four fixes

| # | Root cause (verified in source) | Fix | File |
|---|---|---|---|
| 1 CLI lifecycle | **Real app bug.** After `exit`, the farewell thread sets shutdown after 0.4 s but the loop only waited 0.3 s, so it showed a second `You ›` prompt. Live, that prompt blocks until Enter is pressed; in the test the mocked input ran out. | `_process_command` now returns True on farewell; the text loop waits for shutdown and stops prompting. | `main.py` |
| 2 Permissions | On non-Windows hosts `Path(r"C:\Windows\...").resolve()` is treated as one odd filename, so it never matched `C:\Windows`. Forward slashes, `..` tricks and the `\\?\` prefix were also at risk. | Windows-style paths are compared with Windows rules (case-insensitive, both slashes, `..` collapsed, `\\?\` stripped) on any host. Real `SystemRoot`/`ProgramFiles`/`ProgramData` from the environment are added too. `C:\Windows2` and `C:\WindowsApps` are correctly *not* blocked. | `permissions.py` |
| 3 Ransomware allowlist | The allowlist was fine. The simulation left its 20 fake events (and its alert, and a folder snapshot) in the **live** detector, which could pollute a real evaluation. | After a simulation, only events/alerts/snapshots belonging to the sandbox are purged; real events are kept. **No threshold or allowlist rule changed; detection still fires.** | `security.py` |
| 4 Storage intent | **Not the ML model** — it already returns STORAGE_ANALYZE at 0.99. The regex rule only matched noun-before-verb (`storage … analyze`), not `analyze disk storage`. | Extended that one rule. Checked against 234 phrases (the whole intent dataset + extras): exactly 4 changed, all to the correct intent. PC Health phrases such as `show disk usage` are unchanged. | `brain.py` |

## Files
- **Modified:** `main.py`, `permissions.py`, `security.py`, `brain.py` (CRLF line endings preserved).
- **Created:** `tests/test_stage1_regressions.py`, `STAGE1_REPORT.md`, `backups/stage1_20261203_105315/` (pre-change copies of the four files + `ml_intent.py`).
- Nothing deleted. Your `.env`, SQLite DB, logs, old backups, patch scripts and MP3s are untouched. Your three original test files are unchanged.

## Findings for Stage 2/3 (not yet fixed)
1. **Backup/Restore is a placeholder.** `brain.py` (`Intent.BACKUP_RESTORE`) returns a fixed sentence. `backup_manager.py` already has `preview_restore` / `restore_backup`, but there is no list → select → verify → confirm → restore flow, and no `backup_restore` AI tool.
2. **Auto-lock is not wired to detection.** Nothing calls `AutoLockManager.evaluate_and_lock` except a user-requested dry run. (Safe default — disabled — is correct.)
3. **Simulation alerts look real.** The simulation publishes a normal `RANSOMWARE_ALERT` to the GUI/console. It should be labelled as a test.
4. **`run_harmless_simulation(sandbox_dir=...)` accepts any folder.** It should refuse anything that is not a dedicated temp sandbox.
5. **Tests write into the real `data/` folder** (`data/code_rollbacks/*.bak`, an empty `data/quarantine/`). They should use temp dirs.
6. **Several managers create their own `PermissionsManager`** when none is passed, so a policy change in one may not reach the others. Needs verification.
7. Permissions are enforced for copy/move/rename/organize/delete/process-kill/code-edit; backup restore only checks protected paths; shutdown/restart rely on the brain's yes/no gate. Policy `confirm` handling should be audited end to end.
8. ML weak spots (rules currently cover them): `show me large files` → UNKNOWN (0.37); `find duplicate files` → FIND_FILE (0.73).
9. Product decision for you: `what is using my disk space` is routed to PC Health by the existing rules; I left it alone.

## Still requires Windows 11 / Python 3.12
GUI start/close, Urdu TTS/STT and microphone, `pip install -r requirements.txt` (pyaudio, pycaw), Recycle-Bin delete, real `C:\Windows` behaviour, process listing/kill, battery/uptime in PC Health, and LockWorkStation.

## Status
Stage 1 (audit + the four failures): **complete for the Linux-verifiable scope.**
Stages 2–6: **not started.**
