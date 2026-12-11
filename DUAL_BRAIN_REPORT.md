# AETHER v2.1 — Dual AI Brain: implementation & test report

**Status in one line:** the code is finished and tested on **Linux with a fake llama-server**. **No real model has ever been loaded**, so real local
inference, answer quality, speed, Roman-Urdu quality and the real GUI window are **still untested** (details in sections 6 and 8).

| | |
|---|---|
| Code implementation | ✅ completed |
| Static & automated tests (Linux, fake engine) | ✅ completed — 292 tests, all pass (1 skipped: real-GUI test, needs customtkinter) |
| Local model + llama.cpp installation | ⏳ **pending** (you, see `LOCAL_AI_SETUP.md`) |
| Real local inference test | ⏳ **pending** (first possible at setup Step 6) |
| Windows 11 run (GUI, voice, tests) | ⏳ **pending** |

---

## 1. Architecture

```
                    ┌──────────── brain.process() ────────────┐
 user text/voice →  │ confirmations → help / "ai status" →    │
                    │ [rules-first if the LOCAL brain answers]│
                    │ → _ai_pipeline (unchanged tool loop)    │ → rule engine → ML → fallback message
                    └───────────────────┬─────────────────────┘
                                        │ every model call goes through ONE router
                              _complete_messages()
              ┌─────────────────────────┼───────────────────────────┐
         AUTO │                  ONLINE │                    OFFLINE │
   cloud ──fail/none──► local     cloud only                  local only
   (_complete_cloud)   (_complete_local)                (no cloud call, ever)
                                        │
                              LocalLLMProvider (local_llm.py)
                                        │ LocalEngine interface
                              LlamaServerEngine ── HTTP 127.0.0.1 ──► llama-server.exe (child process) ──► GGUF model
```
* The existing tool pipeline (`_ai_pipeline`, prompt, history, tool parsing, confirmations, permissions, step limit, loop guard) is **reused as is**.
  Only the single function that fetches a completion became a router. The old cloud loop moved unchanged into `_complete_cloud()` (provider order, cool-downs).
* `local_llm.py` is self-contained and engine-agnostic (`LocalEngine` interface). Another engine can be added without touching `brain.py`.

## 2. The three modes
| Mode | Behaviour | Never |
|---|---|---|
| **AUTO** (default) | Cloud first. If no key, all providers cooling down, error, timeout or empty reply → local AI automatically. A failed cloud is **not retried on every message** (existing cool-down: 120 s for HTTP errors, 20 s for network errors). | — |
| **ONLINE** | Cloud only. If it is down: a clear message. | uses/loads the local model |
| **OFFLINE** | Local model only. | makes any cloud API call |
| *rules only* | `--no-ai` or `AETHER_AI_MODE=off`: no AI at all. Runtime only, never saved. | — |

* Mode is chosen in the GUI sidebar or by typing/saying `set ai mode to auto | online | offline`, `ai status`. It is **saved** in `preferences.json` and restored after restart
  (a saved choice beats the `.env` default; `--no-ai` never overwrites it).
* Switching to ONLINE frees the local model's RAM; switching to OFFLINE/AUTO-without-cloud starts loading it **in the background**.
* Status text is produced by one function in the brain, so the GUI/console can only show what actually happened
  (`AUTO — Using Gemini`, `AUTO — Cloud unavailable, using Local AI`, `ONLINE — Cloud provider unavailable`, `OFFLINE — Loading local model…`, `OFFLINE — Local AI ready`, `OFFLINE — Local model not found`, …).
* **Rules-first for the local brain** (my addition, switchable with `AETHER_LOCAL_RULES_FIRST=false`): when the *local* model is the one answering, unmistakable commands
  ("open chrome", "check my pc health", "restore a backup") run instantly through the rule engine, because a 4B model on a laptop CPU is slow. Open-ended questions go to the model.
  Sensitive actions keep their confirmations either way.

## 3. Local engine: why `llama-server`
Chosen over `llama-cpp-python` because it needs **no compiler and no new Python package** (prebuilt `.exe`; AETHER only uses `requests`/`psutil`), a model crash cannot take AETHER down,
RAM is freed by stopping the process, and the whole path could be tested here with a fake server. Details:
* AETHER starts it bound to **127.0.0.1 only** on a random free port, ignores system proxies for it, hides the console window, and logs its output to `logs\llama_server.log`.
* Loading happens in a background thread; one load at a time; one generation at a time; the model is **not reloaded per message**; optional idle unload.
* Messages are trimmed to the context window (oldest turns first); the clock line is moved to the end of the system prompt so llama.cpp's prompt cache keeps working; `<think>` blocks are stripped.
* Shutdown stops the process; a **stale server** left by a crashed run is ended at the next start (only a process named like llama-server).
* Missing model / missing engine / unreachable external server / load failure / timeout → clear messages; the assistant and all rule commands keep working.
* Can instead attach to a server you started yourself (`AETHER_LOCAL_SERVER_URL`).
* `python local_llm.py --check` and `--chat "text"` are diagnostics for setup.

## 4. Safety (tool calling through the local model)
All verified by tests with a scripted "model": sensitive tools (delete, shutdown) still need the user's yes; a later "no" cancels; unknown/made-up tools are refused and nothing runs;
malformed JSON runs nothing and the model gets **one** chance to correct it, then the request fails safely to the rule engine; repeated identical tool calls are stopped; the step limit holds;
protected Windows paths remain protected; no API key appears in any status text. **Not tested:** how well a *real* 4B model produces valid tool JSON.

## 5. Files
**Modified (7):** `brain.py`, `core.py`, `env_loader.py`, `interface.py`, `main.py`, `command_registry.py` (+1 command: `set ai mode…`), `.env.example` (documentation of new options only).
**New (7):** `local_llm.py`, `LOCAL_AI_SETUP.md`, `DUAL_BRAIN_REPORT.md`, `tests/test_dual_brain.py`, `tests/test_local_llm.py`, `tests/test_gui_ai_modes.py`, `tests/fake_llama_server.py` (a test helper — not an AI model).
**Backups:** `backups/dual_brain_20261208_103144/` — `brain.py`, `core.py`, `env_loader.py`, `interface.py`, `main.py`, `command_registry.py`, `.env.example`, `tests/test_help_commands.py` (all verified identical to the pre-change versions).
**Not touched:** your real `.env` (the sandbox copy is unchanged), `data\`, `logs\`, `backups\`, preferences, the cloud provider code (`_call_gemini/_anthropic/_openai_compatible`, `_provider_chain`), `voice.py`, `actions.py`, security/permissions/backup modules.
No packages were installed, no environment created, no model downloaded, PATH untouched.

**Config added** (all in `preferences.json`/`.env`, no machine-specific defaults): `ai_mode` (now saved — it was env-only before), `local_engine`, `local_ai_dir`, `local_model_path`, `local_model_name`,
`local_engine_path`, `local_server_url`, `local_context_size` (8192), `local_temperature` (0.6), `local_max_tokens` (512), `local_timeout` (180 s), `local_load_timeout` (240 s), `local_threads`, `local_extra_args`,
`local_idle_unload_minutes`, `local_rules_first`. `env_loader.py` got matching `AETHER_LOCAL_*` names and a boolean parser (without it `false` would have been read as true).

## 6. Test results (Linux, Python 3.12.3, no network, no real model)
`python -m unittest discover -s tests` → **292 tests, 291 passed, 0 failed, 1 skipped.** Before this work: 135.

| Module | Tests | Covers |
|---|---|---|
| `test_dual_brain` | 88 | config & persistence, AUTO/ONLINE/OFFLINE routing, cool-down, rules-first, mode switching, shared history, Roman Urdu/Urdu pass-through, status lines, `ai status`/`set ai mode`, tool-safety with a local model, console icons, real provider ↔ fake server end-to-end, fresh install with nothing installed |
| `test_local_llm` | 46 | detection, **real child process + HTTP** (start/stop, loopback-only, proxies ignored, crash/timeout/bad-model errors, stale-server cleanup, concurrency, idle unload, external server, **shutdown races**), diagnostic command |
| `test_gui_ai_modes` | 23 | selector logic, persistence across a simulated restart, status text/colours, error display, provider switching, loading state (GUI libraries **stubbed**) |
| earlier suites | 135 | unchanged and still passing |

Other checks: all existing suites pass unchanged; your real `data\` and `logs\` are byte-identical before/after a full run; the real `main.py` was run end-to-end (text mode) against a fake llama-server in the real folder layout:
offline conversation, instant rule command, AUTO/ONLINE/OFFLINE switching, status display, saved mode restored on the next launch, clean exit with **no surviving process** in four shutdown scenarios (incl. exit while loading).
**Mutation testing:** 24 deliberate breakages of routing, safety, persistence, shutdown, GUI colours and the local provider were all caught (a few needed new tests first); 2 of 3 shutdown-race breakages were caught (the third is functionally equivalent).

**Bugs found and fixed during this work** (by the tests or by running the real app): a status deadlock at start-up; "Cloud unavailable" wrongly shown when there was simply no key; a **spawn-after-shutdown race** that could leave an engine running; console showing a red ✘ for a healthy local AI;
duplicated words in the status header; fragile status-text sniffing in the GUI; status refresh doing network I/O on the GUI thread; a test depending on a newer psutil.

## 7. Behaviour changes you may notice
* `AETHER_AI_MODE` in `.env` is now only the **default**; the mode you click is saved and wins afterwards. `off` still means rules-only (runtime only).
* The old AI ON/OFF switch is replaced by the AUTO/ONLINE/OFFLINE selector. Rules-only is reached with `--no-ai`.
* With no cloud key, AUTO now means "local AI" instead of "rules only" (once the model is installed). Until then you get the same fallback as before, with a clearer explanation.

## 8. Known limitations (please read)
1. **Real local inference is untested.** I cannot say how good Qwen3-4B's answers, Roman-Urdu/Urdu quality, or tool-calling are. A 4B model may produce invalid tool JSON; AETHER handles that safely (one correction, then the rule engine), and rules-first covers common commands.
2. **Speed (estimate, not measured):** CPU-only, a few words per second. AETHER's system prompt is long (about 2,500 tokens), so the first message after loading is the slowest; later messages reuse llama.cpp's prompt cache. There is **no streaming** (a reply appears when finished) and **no cancel button**; one answer is generated at a time (limit `AETHER_LOCAL_TIMEOUT`, 180 s).
3. **AUTO with a blackholed network** (connection hangs instead of failing): the first message can wait up to the cloud timeout (`api_timeout`, 20 s, existing retry logic) before falling back; afterwards the cool-down keeps AUTO quick. Immediate failures (no internet, refused, bad key) fall back at once.
4. **"OFFLINE" is offline for the AI brain only.** Speech *recognition* uses Google's online service (`recognize_google`), and the nicest text-to-speech voices use online edge-tts (it falls back to the offline Windows voice). Fully offline voice is a separate piece of work.
5. The **real GUI window was not rendered**: the selector uses customtkinter's `CTkSegmentedButton` (options such as colours and `set("")` are untested against your installed customtkinter version). The GUI *logic* is tested with stubs.
6. Only one engine adapter exists (`llama-server`). A `llama-cpp-python` adapter was not written (the interface is ready for it).
7. If AETHER is force-killed, its engine may keep running until the next AETHER start (which ends it) or `Stop-Process -Name llama-server`.
8. Rules-first reuses the existing rule engine, so any phrase it wrongly treats as a command will be run as one (turn off with `AETHER_LOCAL_RULES_FIRST=false`).
9. The model/engine locations are set in `.env`/`preferences.json`; there is no GUI settings page or in-app download for them (by design: no downloads without you).
10. The Windows steps in `LOCAL_AI_SETUP.md` follow the official download pages but are **untested on Windows**; the exact model file name inside the Hugging Face repository could not be confirmed (a fallback is given).
