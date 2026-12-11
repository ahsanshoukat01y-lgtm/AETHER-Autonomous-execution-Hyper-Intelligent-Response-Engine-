"""
AETHER — Local AI provider (llama.cpp).

Gives the AI brain a genuine on-device conversational LLM that works with NO internet.

Design
------
* `LocalEngine`          small interface (start / stop / chat). Another engine (for example an in-process
                         llama-cpp-python adapter) can be added later without touching brain.py.
* `LlamaServerEngine`    runs llama.cpp's own `llama-server` (a prebuilt .exe, no compiler needed) as a child
                         process bound to 127.0.0.1 only, and talks to it over its OpenAI-compatible HTTP API.
                         Or it attaches to a server you already started (`local_server_url`).
* `LocalLLMProvider`     what the brain uses: model/engine detection, background loading (never blocks the GUI),
                         one-model-at-a-time generation, context trimming, status callbacks, idle unload,
                         clean shutdown.

No new Python packages are needed: it only uses `requests` (already a dependency) and `psutil`.

Run `python local_llm.py --check` to see what AETHER finds, and `python local_llm.py --chat "hello"` to load the
model and ask one question.
"""

from __future__ import annotations

import atexit
import os
import re
import shlex
import shutil
import socket
import subprocess
import sys
import threading
import time
from abc import ABC, abstractmethod
from pathlib import Path
from typing import Any, Callable, Optional, Sequence

import requests

from core import BASE_DIR, LOG_DIR, log

# ───────────────────────── states ─────────────────────────

STATE_MODEL_MISSING  = "model_missing"    # no .gguf file found
STATE_ENGINE_MISSING = "engine_missing"   # llama-server not found
STATE_STOPPED        = "stopped"          # everything is installed; model not loaded (yet)
STATE_LOADING        = "loading"
STATE_READY          = "ready"
STATE_ERROR          = "error"            # tried to start/generate and failed

IS_WINDOWS = os.name == "nt"
ENGINE_EXE = "llama-server.exe" if IS_WINDOWS else "llama-server"

# Appended to AETHER's normal system prompt when a small local model answers.
_LOCAL_PROMPT_NOTES = (
    "\n\nLOCAL MODEL NOTES\n"
    "• Do not write <think> tags or show your reasoning; answer directly.\n"
    "• To use a tool, output exactly one JSON object and nothing else.\n"
    "• If the user writes Roman Urdu (Urdu in English letters), answer in Roman Urdu; "
    "if they write Urdu script, answer in Urdu script.\n"
)


class LocalLLMError(RuntimeError):
    """The local model/engine failed while loading or generating."""


class LocalLLMUnavailable(LocalLLMError):
    """The local AI is not installed/configured (model or engine missing, server unreachable)."""

    def __init__(self, message: str, state: str = STATE_ERROR):
        super().__init__(message)
        self.state = state


# ───────────────────────── helpers (pure, unit-tested) ─────────────────────────

_THINK_RE = re.compile(r"<think>.*?</think>", re.S | re.I)


def strip_thinking(text: str) -> str:
    """Remove <think>…</think> blocks and chat-template leftovers some models emit."""
    t = _THINK_RE.sub("", text or "")
    if re.match(r"\s*<think>", t, re.I):          # thinking started but never finished (cut off by max_tokens)
        return ""
    t = re.sub(r"<\|(?:im_end|im_start|endoftext)\|>", "", t)
    return t.strip()


def estimate_tokens(text: str) -> int:
    """Deliberately pessimistic token estimate (Urdu script costs far more tokens per character)."""
    if not text:
        return 0
    non_ascii = sum(1 for ch in text if ord(ch) > 127)
    return int((len(text) - non_ascii) / 3.2 + non_ascii / 1.2) + 4


def _cache_friendly(system: str) -> str:
    """
    llama.cpp re-uses the already-processed beginning of the prompt. The clock line changes every minute,
    so move it to the END of the system prompt, where it cannot invalidate the long static tool list.
    """
    m = re.search(r"^Current date/time: .*$\n?", system, re.M)
    if not m:
        return system
    line = m.group(0).strip()
    return (system[:m.start()] + system[m.end():]).rstrip() + "\n" + line + "\n"


def fit_messages(system: str, messages: Sequence[dict], context_size: int, max_tokens: int) -> list[dict]:
    """
    Make (system + messages) fit in the model's context window. The oldest conversation turns are dropped
    first; the newest user message is always kept (middle-truncated if it alone is too long). Raises
    LocalLLMError if even the system prompt cannot fit.
    """
    budget = max(256, int(context_size) - int(max_tokens) - 64)
    sys_cost = estimate_tokens(system)
    if sys_cost > budget - 64:
        raise LocalLLMError(
            f"local_context_size ({context_size}) is too small for AETHER's prompt "
            f"(needs about {sys_cost + int(max_tokens) + 160}). Increase AETHER_LOCAL_CONTEXT_SIZE.")
    msgs = [dict(m) for m in messages]
    cost = lambda ms: sys_cost + sum(estimate_tokens(m.get("content", "")) + 6 for m in ms)
    while len(msgs) > 1 and cost(msgs) > budget:
        msgs.pop(0)
    while msgs and msgs[0].get("role") != "user":      # a conversation must start with the user
        msgs.pop(0)
    if msgs and cost(msgs) > budget:                    # a single huge message (e.g. a long TOOL_RESULT)
        allowed_chars = max(200, int((budget - sys_cost - 12) * 2.5))
        c = msgs[-1].get("content", "")
        if len(c) > allowed_chars:
            half = allowed_chars // 2
            msgs[-1]["content"] = c[:half] + "\n…[trimmed to fit the local model's context]…\n" + c[-half:]
    return msgs


def resolve_local_dir(cfg: Any) -> Path:
    raw = (getattr(cfg, "local_ai_dir", "") or "").strip()
    return Path(raw).expanduser() if raw else BASE_DIR / "local_ai"


def find_model(cfg: Any) -> tuple[Optional[Path], str]:
    """Return (path-or-None, human explanation). Never loads anything."""
    explicit = (getattr(cfg, "local_model_path", "") or "").strip()
    if explicit:
        p = Path(explicit).expanduser()
        if p.is_file():
            return p, str(p)
        return None, f"model file not found: {p}"
    models_dir = resolve_local_dir(cfg) / "models"
    if not models_dir.is_dir():
        return None, f"no model found — put a .gguf file in {models_dir}"
    files = sorted(p for p in models_dir.rglob("*.gguf") if "mmproj" not in p.name.lower() and p.is_file())
    wanted = (getattr(cfg, "local_model_name", "") or "").strip().lower()
    if wanted:
        files = [p for p in files if wanted in p.name.lower()]
        if not files:
            return None, f"no .gguf file matching '{wanted}' in {models_dir}"
    if not files:
        return None, f"no .gguf file found in {models_dir}"
    return files[0], str(files[0])


def find_engine(cfg: Any) -> tuple[Optional[Path], str]:
    """Locate llama-server(.exe). Returns (path-or-None, explanation)."""
    explicit = (getattr(cfg, "local_engine_path", "") or "").strip()
    if explicit:
        p = Path(explicit).expanduser()
        if p.is_dir():
            p = p / ENGINE_EXE
        if p.is_file():
            return p, str(p)
        return None, f"llama-server not found at: {p}"
    base = resolve_local_dir(cfg)
    for folder in (base / "llama.cpp", base / "engine", base):
        if folder.is_dir():
            hit = next(iter(sorted(folder.rglob(ENGINE_EXE))), None)
            if hit is not None:
                return hit, str(hit)
    on_path = shutil.which("llama-server")
    if on_path:
        return Path(on_path), on_path
    return None, f"llama-server not found — unzip llama.cpp into {base / 'llama.cpp'}"


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


# ───────────────────────── engine interface ─────────────────────────

class LocalEngine(ABC):
    """What the provider needs from an inference engine. Implement this to add another engine."""

    name = "engine"

    @abstractmethod
    def start(self) -> None:
        """Load the model; block until it can answer. Raise LocalLLMUnavailable / LocalLLMError."""

    @abstractmethod
    def stop(self) -> None:
        """Unload the model and free its memory. Must be safe to call repeatedly."""

    def close(self) -> None:
        """Final shutdown: like stop(), but the engine must never start again. Default: just stop()."""
        self.stop()

    @abstractmethod
    def is_running(self) -> bool: ...

    @abstractmethod
    def chat(self, messages: list[dict], temperature: float, max_tokens: int, timeout: float) -> str:
        """Return the assistant's reply text (system message already included in `messages`)."""


class LlamaServerEngine(LocalEngine):
    """llama.cpp `llama-server` as a supervised child process (or an already-running external server)."""

    name = "llama-server"

    def __init__(
        self,
        model_path: Optional[Path],
        command_prefix: Sequence[str],
        *,
        context_size: int = 8192,
        threads: int = 0,
        extra_args: str = "",
        load_timeout: float = 240.0,
        external_url: str = "",
        log_path: Optional[Path] = None,
        pid_file: Optional[Path] = None,
        process_name_hint: str = "llama-server",
    ):
        self.model_path = Path(model_path) if model_path else None
        self.command_prefix = list(command_prefix)
        self.context_size = int(context_size)
        self.threads = int(threads)
        self.extra_args = extra_args or ""
        self.load_timeout = float(load_timeout)
        self.external_url = (external_url or "").strip().rstrip("/")
        if self.external_url.endswith("/v1"):
            self.external_url = self.external_url[:-3]
        self.log_path = log_path
        self.pid_file = pid_file
        self.process_name_hint = process_name_hint
        self._proc: Optional[subprocess.Popen] = None
        self._proc_lock = threading.Lock()          # guards spawning/stopping so shutdown can never race a start
        self._closed = False                        # set by close(): this engine will never spawn again
        self._logfile = None
        self._base = self.external_url
        self._http = requests.Session()
        self._http.trust_env = False            # never send localhost traffic through a system/corporate proxy

    # -- helpers --

    @property
    def base_url(self) -> str:
        return self._base

    def _command(self, port: int) -> list[str]:
        cmd = [*self.command_prefix, "-m", str(self.model_path), "-c", str(self.context_size),
               "--host", "127.0.0.1", "--port", str(port)]          # loopback only: never reachable from the network
        if self.threads > 0:
            cmd += ["-t", str(self.threads)]
        if self.extra_args.strip():
            cmd += shlex.split(self.extra_args, posix=not IS_WINDOWS)
        return cmd

    def _health(self) -> str:
        """'ready' | 'loading' | 'down'."""
        try:
            r = self._http.get(f"{self._base}/health", timeout=2)
            if r.status_code == 200:
                return "ready"
            if r.status_code == 503:
                return "loading"
            if r.status_code == 404:                              # other OpenAI-compatible servers have no /health
                r2 = self._http.get(f"{self._base}/v1/models", timeout=2)
                return "ready" if r2.status_code == 200 else "down"
            return "down"
        except requests.RequestException:
            return "down"

    def _kill_stale(self) -> None:
        """A previous AETHER run may have crashed and left its llama-server running (RAM!). End only that one."""
        if not self.pid_file or not self.pid_file.is_file():
            return
        try:
            import psutil
            pid = int(self.pid_file.read_text(encoding="utf-8").strip())
            proc = psutil.Process(pid)
            if self.process_name_hint.lower() in proc.name().lower():
                log.warning(f"Local AI: ending a stale {proc.name()} left by an earlier run (pid {pid}).")
                proc.terminate()
                proc.wait(timeout=5)
        except Exception:
            pass
        finally:
            try:
                self.pid_file.unlink()
            except OSError:
                pass

    def _tail_log(self, lines: int = 6) -> str:
        try:
            if self.log_path and self.log_path.is_file():
                data = self.log_path.read_text(encoding="utf-8", errors="replace").splitlines()
                return " | ".join(x.strip() for x in data[-lines:] if x.strip())[-500:]
        except OSError:
            pass
        return ""

    # -- LocalEngine --

    def is_running(self) -> bool:
        if self.external_url:
            return self._health() == "ready"
        return self._proc is not None and self._proc.poll() is None

    def start(self) -> None:
        if self.external_url:
            deadline = time.monotonic() + min(self.load_timeout, 15.0)
            while time.monotonic() < deadline:
                st = self._health()
                if st == "ready":
                    return
                time.sleep(0.5)
            raise LocalLLMUnavailable(f"No local AI server answered at {self.external_url}.", STATE_ERROR)

        if self.is_running():
            return
        if self.model_path is None or not self.model_path.is_file():
            raise LocalLLMUnavailable(f"Model file not found: {self.model_path}", STATE_MODEL_MISSING)
        with self._proc_lock:                                       # spawn atomically w.r.t. stop()/close()
            if self._closed:
                raise LocalLLMError("Local AI has been shut down.")
            if self._proc is not None and self._proc.poll() is None:
                return
            self._kill_stale()
            port = _free_port()
            self._base = f"http://127.0.0.1:{port}"
            cmd = self._command(port)
            try:
                if self.log_path:
                    self.log_path.parent.mkdir(parents=True, exist_ok=True)
                    self._logfile = open(self.log_path, "ab")
                flags = getattr(subprocess, "CREATE_NO_WINDOW", 0) if IS_WINDOWS else 0
                proc = subprocess.Popen(
                    cmd, stdin=subprocess.DEVNULL, stdout=self._logfile or subprocess.DEVNULL,
                    stderr=subprocess.STDOUT, creationflags=flags)
            except FileNotFoundError as exc:
                raise LocalLLMUnavailable(f"Could not start llama-server: {exc}", STATE_ENGINE_MISSING) from exc
            except OSError as exc:
                raise LocalLLMError(f"Could not start llama-server: {exc}") from exc
            self._proc = proc
            if self.pid_file:
                try:
                    self.pid_file.parent.mkdir(parents=True, exist_ok=True)
                    self.pid_file.write_text(str(proc.pid), encoding="utf-8")
                except OSError:
                    pass
        log.info(f"Local AI: starting llama-server (pid {proc.pid}) on {self._base} — model {self.model_path.name}")

        deadline = time.monotonic() + self.load_timeout
        while time.monotonic() < deadline:
            if self._closed or self._proc is not proc:              # stop()/close() ran while we were loading
                raise LocalLLMError("Local AI was stopped while the model was loading.")
            if proc.poll() is not None:
                code = proc.returncode
                tail = self._tail_log()
                self.stop()
                raise LocalLLMError(f"llama-server exited while loading (code {code}). {tail}".strip())
            if self._health() == "ready":
                log.info("Local AI: model loaded and ready.")
                return
            time.sleep(0.4)
        self.stop()
        raise LocalLLMError(f"Loading the model took longer than {self.load_timeout:.0f}s "
                            f"(raise AETHER_LOCAL_LOAD_TIMEOUT or use a smaller model).")

    def close(self) -> None:
        """Final shutdown: stop the process and refuse every future start (closes the 'spawn after shutdown' race)."""
        self._closed = True
        self.stop()

    def stop(self) -> None:
        with self._proc_lock:
            proc, self._proc = self._proc, None
        if proc is not None and proc.poll() is None:
            try:
                proc.terminate()
                proc.wait(timeout=5)
            except Exception:
                try:
                    proc.kill()
                    proc.wait(timeout=3)
                except Exception:
                    pass
        if self._logfile is not None:
            try:
                self._logfile.close()
            except OSError:
                pass
            self._logfile = None
        if proc is not None and self.pid_file:
            try:
                self.pid_file.unlink()
            except OSError:
                pass

    def chat(self, messages: list[dict], temperature: float, max_tokens: int, timeout: float) -> str:
        payload = {
            "model": self.model_path.name if self.model_path else "local",
            "messages": messages,
            "temperature": float(temperature),
            "max_tokens": int(max_tokens),
            "stream": False,
            "cache_prompt": True,               # llama.cpp: reuse the already-processed prompt prefix
        }
        try:
            r = self._http.post(f"{self._base}/v1/chat/completions", json=payload, timeout=(5, float(timeout)))
        except requests.exceptions.Timeout as exc:
            raise LocalLLMError(f"Local model did not answer within {timeout:.0f}s.") from exc
        except requests.exceptions.ConnectionError as exc:
            raise LocalLLMError(f"Local AI server is not reachable ({exc.__class__.__name__}).") from exc
        if r.status_code == 503:
            raise LocalLLMError("Local model is still loading.")
        if r.status_code >= 400:
            detail = ""
            try:
                body = r.json()
                err = body.get("error", body) if isinstance(body, dict) else body
                detail = err.get("message", "") if isinstance(err, dict) else str(err)
            except Exception:
                detail = r.text[:200]
            raise LocalLLMError(f"Local AI HTTP {r.status_code}: {detail[:200]}")
        try:
            content = r.json()["choices"][0]["message"].get("content") or ""
        except (KeyError, IndexError, ValueError, TypeError) as exc:
            raise LocalLLMError(f"Unexpected reply from the local AI server: {exc}") from exc
        return strip_thinking(content)


# ───────────────────────── the provider the brain uses ─────────────────────────

class LocalLLMProvider:
    """Owns the local engine's life cycle and presents one simple call: `complete()`."""

    def __init__(
        self,
        cfg: Any,
        *,
        engine_factory: Optional[Callable[[], LocalEngine]] = None,
        on_status: Optional[Callable[[str, str], None]] = None,
    ):
        self.cfg = cfg
        self._engine_factory = engine_factory          # tests / alternative engines
        self._engine: Optional[LocalEngine] = None
        self._listeners: list[Callable[[str, str], None]] = [on_status] if on_status else []
        self._state_lock = threading.RLock()
        self._load_lock = threading.Lock()             # one load at a time
        self._gen_lock = threading.Lock()              # one generation at a time (RAM-friendly)
        self._state = STATE_STOPPED
        self._detail = ""
        self._last_used = time.monotonic()
        self._idle_timer: Optional[threading.Timer] = None
        self._closed = False
        self.refresh_availability()
        atexit.register(self.shutdown)

    # ── status ──

    def add_listener(self, cb: Callable[[str, str], None]) -> None:
        self._listeners.append(cb)

    def _set_state(self, state: str, detail: str = "") -> None:
        with self._state_lock:
            changed = (state, detail) != (self._state, self._detail)
            self._state, self._detail = state, detail
        if changed:
            for cb in list(self._listeners):
                try:
                    cb(state, detail)
                except Exception:
                    pass

    @property
    def state(self) -> str:
        return self._state

    @property
    def detail(self) -> str:
        return self._detail

    @property
    def model_name(self) -> str:
        if getattr(self.cfg, "local_server_url", "").strip():
            return (getattr(self.cfg, "local_model_name", "") or "external server").strip()
        path, _ = find_model(self.cfg)
        return path.stem if path else (getattr(self.cfg, "local_model_name", "") or "—")

    def is_ready(self) -> bool:
        return self._state == STATE_READY and self._engine is not None and self._engine.is_running()

    def is_available(self) -> bool:
        """Installed and configured (model + engine found, or an external server URL set). Cheap; loads nothing."""
        self.refresh_availability()
        return self._state not in (STATE_MODEL_MISSING, STATE_ENGINE_MISSING)

    def refresh_availability(self) -> str:
        """
        Re-inspect the disk. Does not touch a loaded/loading model, and a previous ERROR is kept
        (so the real failure message stays visible) until the next load attempt.
        """
        with self._state_lock:
            current = self._state
        if current in (STATE_LOADING, STATE_READY):
            return current

        def _settle(state: str, detail: str) -> str:
            if state == STATE_STOPPED and current == STATE_ERROR:
                return STATE_ERROR                           # keep the error and its message
            self._set_state(state, detail)
            return state

        if self._engine_factory is not None:
            return _settle(STATE_STOPPED, "ready to load")
        if (getattr(self.cfg, "local_server_url", "") or "").strip():
            return _settle(STATE_STOPPED, f"external server {self.cfg.local_server_url}")
        model, why_model = find_model(self.cfg)
        if model is None:
            self._set_state(STATE_MODEL_MISSING, why_model)
            return STATE_MODEL_MISSING
        engine, why_engine = find_engine(self.cfg)
        if engine is None:
            self._set_state(STATE_ENGINE_MISSING, why_engine)
            return STATE_ENGINE_MISSING
        return _settle(STATE_STOPPED, f"{model.name} (not loaded)")

    def status(self) -> dict:
        return {
            "state": self._state,
            "detail": self._detail,
            "engine": getattr(self.cfg, "local_engine", "llama-server"),
            "model": self.model_name,
            "available": self._state not in (STATE_MODEL_MISSING, STATE_ENGINE_MISSING),
            "ready": self._state == STATE_READY,           # cached: a status refresh (GUI thread) must never do network I/O
        }

    # ── engine creation ──

    def _make_engine(self) -> LocalEngine:
        if self._engine_factory is not None:
            return self._engine_factory()
        kind = (getattr(self.cfg, "local_engine", "llama-server") or "llama-server").strip().lower()
        if kind != "llama-server":
            raise LocalLLMUnavailable(f"Unsupported local engine '{kind}'. Supported: llama-server.", STATE_ENGINE_MISSING)
        base = resolve_local_dir(self.cfg)
        url = (getattr(self.cfg, "local_server_url", "") or "").strip()
        if url:
            return LlamaServerEngine(None, [], external_url=url,
                                     load_timeout=float(self.cfg.local_load_timeout))
        model, why_model = find_model(self.cfg)
        if model is None:
            raise LocalLLMUnavailable(f"Local AI model not found: {why_model}", STATE_MODEL_MISSING)
        engine, why_engine = find_engine(self.cfg)
        if engine is None:
            raise LocalLLMUnavailable(f"Local AI engine not found: {why_engine}", STATE_ENGINE_MISSING)
        return LlamaServerEngine(
            model, [str(engine)],
            context_size=int(self.cfg.local_context_size), threads=int(self.cfg.local_threads),
            extra_args=str(self.cfg.local_extra_args), load_timeout=float(self.cfg.local_load_timeout),
            log_path=LOG_DIR / "llama_server.log", pid_file=base / "llama-server.pid")

    # ── loading / unloading ──

    def ensure_ready(self) -> None:
        """Load the model if needed (blocking). Raises LocalLLMUnavailable / LocalLLMError."""
        if self._closed:
            raise LocalLLMError("Local AI has been shut down.")
        if self.is_ready():
            return
        with self._load_lock:
            if self.is_ready():
                return
            self.refresh_availability()
            if self._state in (STATE_MODEL_MISSING, STATE_ENGINE_MISSING):
                raise LocalLLMUnavailable(self._detail or "Local AI is not installed.", self._state)
            try:
                if self._engine is None:
                    self._engine = self._make_engine()
                self._set_state(STATE_LOADING, f"loading {self.model_name}…")
                engine = self._engine
                engine.start()
                if self._closed:                                     # shutdown happened while we were loading
                    engine.close()
                    raise LocalLLMError("Local AI has been shut down.")
                self._set_state(STATE_READY, f"{self.model_name} ready")
            except LocalLLMUnavailable as exc:
                self._engine = None
                self._set_state(exc.state, str(exc))
                raise
            except LocalLLMError as exc:
                self._set_state(STATE_ERROR, str(exc))
                raise
            except Exception as exc:                       # never let an engine bug escape as a crash
                self._set_state(STATE_ERROR, f"{type(exc).__name__}: {exc}")
                raise LocalLLMError(f"{type(exc).__name__}: {exc}") from exc

    def start_async(self) -> bool:
        """Begin loading in the background (the GUI stays responsive). Returns False if there is nothing to do."""
        if self._closed or self._state in (STATE_LOADING, STATE_READY):
            return False
        if not self.is_available():
            return False

        def _run() -> None:
            try:
                self.ensure_ready()
            except Exception as exc:
                log.warning(f"Local AI could not be loaded: {exc}")

        threading.Thread(target=_run, name="AETHER-LocalAI-Load", daemon=True).start()
        return True

    def unload(self) -> None:
        """Free the model's RAM. The next request loads it again."""
        self._cancel_idle_timer()
        with self._load_lock:
            eng, self._engine = self._engine, None
            if eng is not None:
                try:
                    eng.stop()
                except Exception:
                    pass
            if not self._closed:
                self._state = STATE_STOPPED
        if not self._closed:
            self.refresh_availability()

    def shutdown(self) -> None:
        """Application exit: stop the engine process for good. Safe to call more than once."""
        if self._closed:
            return
        self._closed = True
        self._cancel_idle_timer()
        eng, self._engine = self._engine, None
        if eng is not None:
            try:
                eng.close()                       # permanent: a load that is still in flight can no longer spawn a server
            except Exception:
                pass
        self._state, self._detail = STATE_STOPPED, "shut down"

    # ── idle unload ──

    def _cancel_idle_timer(self) -> None:
        t, self._idle_timer = self._idle_timer, None
        if t is not None:
            t.cancel()

    def _schedule_idle_unload(self) -> None:
        minutes = int(getattr(self.cfg, "local_idle_unload_minutes", 0) or 0)
        self._cancel_idle_timer()
        if minutes <= 0 or self._closed:
            return
        t = threading.Timer(minutes * 60.0, self._idle_check, args=(minutes,))
        t.daemon = True
        self._idle_timer = t
        t.start()

    def _idle_check(self, minutes: int) -> None:
        if self._closed or self._gen_lock.locked():
            return
        if time.monotonic() - self._last_used >= minutes * 60.0 - 1.0:
            log.info(f"Local AI idle for {minutes} min — unloading the model to free RAM.")
            self.unload()

    # ── generation ──

    def complete(self, messages: Sequence[dict], system: str, *,
                 temperature: Optional[float] = None, max_tokens: Optional[int] = None) -> str:
        """The call the brain makes. Returns the reply text; raises LocalLLMUnavailable / LocalLLMError."""
        temp = float(self.cfg.local_temperature if temperature is None else temperature)
        limit = int(self.cfg.local_max_tokens if max_tokens is None else max_tokens)
        sys_prompt = _cache_friendly(system).rstrip() + _LOCAL_PROMPT_NOTES
        fitted = fit_messages(sys_prompt, messages, int(self.cfg.local_context_size), limit)
        payload = [{"role": "system", "content": sys_prompt}, *fitted]

        last_exc: Optional[Exception] = None
        for attempt in (1, 2):                          # 2nd attempt: the engine process died between requests
            self.ensure_ready()
            try:
                with self._gen_lock:
                    self._last_used = time.monotonic()
                    text = self._engine.chat(payload, temp, limit, float(self.cfg.local_timeout))  # type: ignore[union-attr]
                    self._last_used = time.monotonic()
                if not text.strip():
                    raise LocalLLMError("The local model returned an empty reply.")
                self._schedule_idle_unload()
                return text
            except LocalLLMUnavailable:
                raise
            except LocalLLMError as exc:
                last_exc = exc
                if attempt == 1 and self._engine is not None and not self._engine.is_running():
                    log.warning("Local AI engine stopped unexpectedly — restarting it once.")
                    self._set_state(STATE_STOPPED, "engine stopped; restarting")
                    self._engine = None
                    continue
                self._set_state(STATE_ERROR, str(exc))
                raise
        raise LocalLLMError(str(last_exc or "local AI failed"))


# ───────────────────────── command-line diagnostic ─────────────────────────

def _main(argv: list[str]) -> int:
    import argparse
    from core import AetherConfig

    ap = argparse.ArgumentParser(description="AETHER local AI diagnostic")
    ap.add_argument("--check", action="store_true", help="show what AETHER finds (loads nothing)")
    ap.add_argument("--chat", metavar="TEXT", help="load the model and send one message")
    args = ap.parse_args(argv)
    cfg = AetherConfig.load()
    model, why_m = find_model(cfg)
    engine, why_e = find_engine(cfg)
    print(f"Local AI folder : {resolve_local_dir(cfg)}")
    print(f"Model           : {'FOUND  ' if model else 'MISSING'} {why_m}")
    print(f"Engine          : {'FOUND  ' if engine else 'MISSING'} {why_e}")
    if (cfg.local_server_url or "").strip():
        print(f"External server : {cfg.local_server_url}")
    print(f"Context / tokens: {cfg.local_context_size} / {cfg.local_max_tokens}   AI mode: {cfg.ai_mode}")
    if args.chat:
        prov = LocalLLMProvider(cfg, on_status=lambda s, d: print(f"  [{s}] {d}"))
        try:
            print("Reply:", prov.complete([{"role": "user", "content": args.chat}], "You are a helpful assistant."))
            return 0
        except LocalLLMError as exc:
            print(f"FAILED: {exc}")
            return 1
        finally:
            prov.shutdown()
    return 0 if (model and engine) or (cfg.local_server_url or "").strip() else 2


if __name__ == "__main__":
    sys.exit(_main(sys.argv[1:]))
