"""
AETHER - Autonomous Execution & Hyper-Intelligent Response Engine
main.py — Orchestration entry point, life loop, signal handling, startup sequence

Run modes:
    python main.py                → voice + GUI window            (default)
    python main.py --no-gui       → voice only, no window
    python main.py --text         → text-only CLI (no mic, no window)
    python main.py --text --gui   → GUI window with typed input (no microphone)
    python main.py --wake-word    → require "Hey AETHER" before each spoken command
    python main.py --no-ai        → rule engine only (AI brain switched off; not saved)
    AI brain modes (AUTO / ONLINE / OFFLINE) are chosen in the GUI sidebar or with: set ai mode to offline

Dependency chain (NO circular imports):
    core  ←  brain  ←  actions
    core  ←  voice
    core  ←  brain  ←  voice  ←  interface  ←  main

Threading model:
    GUI enabled  → Tk runs on the MAIN thread (required by Tkinter); voice/brain run on workers.
    GUI disabled → main thread runs the CLI loop / waits for shutdown.

Author  : Senior Principal Software Architect
Version : 2.1.0
Python  : 3.10+  (no backslashes inside f-string expressions)
"""

from __future__ import annotations

import argparse
import os
import platform
import re
import signal
import sys
import threading
import time
from datetime import datetime
from pathlib import Path
from typing import Optional

# ── Ensure project root is on sys.path ────────
_ROOT = Path(__file__).parent.resolve()
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

# ── Core must be imported first ───────────────
from core import (
    APP_NAME,
    APP_VERSION,
    AetherKernel,
    Events,
    log,
)


# ─────────────────────────────────────────────
#  ANSI COLOUR HELPERS  (works on Windows 10+)
# ─────────────────────────────────────────────

# On Windows, running an empty shell command enables ANSI escape processing.
if platform.system() == "Windows":
    try:
        os.system("")
    except Exception:
        pass

_SUPPORTS_ANSI = bool(os.environ.get("FORCE_COLOR")) or (
    hasattr(sys.stdout, "isatty") and sys.stdout.isatty()
)


def _c(code: str, text: str) -> str:
    return f"\033[{code}m{text}\033[0m" if _SUPPORTS_ANSI else text


def _cyan(t: str)    -> str: return _c("96", t)
def _green(t: str)   -> str: return _c("92", t)
def _yellow(t: str)  -> str: return _c("93", t)
def _red(t: str)     -> str: return _c("91", t)
def _bold(t: str)    -> str: return _c("1",  t)
def _dim(t: str)     -> str: return _c("2",  t)


# ─────────────────────────────────────────────
#  STARTUP BANNER
# ─────────────────────────────────────────────

_BANNER = r"""
     ___    ___   _____  _   _  _____  ____
    / _ \  | __| |_   _|| | | || ____||  _ \
   | |_| | | _|    | |  | |_| ||  _|  | |_) |
   |_| |_| |___|   |_|  |_____||_____||____/

"""


def _print_banner(mode: str) -> None:
    width = 60
    print()
    print(_cyan(_BANNER))
    print(_bold(_cyan("  " + "─" * (width - 2))))
    title = "AETHER  ·  Autonomous Execution & Hyper-Intelligent Response Engine"
    print(_bold(_cyan("  " + title.center(width - 2))))
    version_line = "Version " + APP_VERSION + "   ·   Python " + sys.version.split()[0]
    print(_dim("  " + version_line.center(width - 2)))
    date_line = datetime.now().strftime("%A, %d %B %Y  ·  %H:%M:%S")
    print(_dim("  " + date_line.center(width - 2)))
    print(_bold(_cyan("  " + "─" * (width - 2))))
    print(_yellow("  Mode     : " + mode))
    print(_yellow("  Platform : " + platform.system() + " " + platform.release() + " [" + platform.machine() + "]"))
    print(_bold(_cyan("  " + "─" * (width - 2))))
    print()


# ─────────────────────────────────────────────
#  DEPENDENCY CHECKER
# ─────────────────────────────────────────────

def _check_dependencies() -> dict[str, bool]:
    """
    Non-fatal dependency check.
    Returns a status dict — missing optional libs degrade gracefully.
    """
    checks: dict[str, bool] = {}

    # Required
    for pkg in ("requests", "psutil"):
        try:
            __import__(pkg)
            checks[pkg] = True
        except ImportError:
            checks[pkg] = False
            log.error(f"REQUIRED package missing: {pkg}  →  pip install {pkg}")

    # Optional but strongly recommended
    optional = {
        "dotenv":             "python-dotenv",
        "speech_recognition": "SpeechRecognition",
        "pyaudio":            "pyaudio",
        "edge_tts":           "edge-tts",
        "pyttsx3":            "pyttsx3",
        "pygame":             "pygame",
        "customtkinter":      "customtkinter",
        "send2trash":         "send2trash",
    }
    for import_name, install_name in optional.items():
        try:
            __import__(import_name)
            checks[import_name] = True
        except ImportError:
            checks[import_name] = False
            log.warning(f"Optional package not found: {install_name}  →  pip install {install_name}")

    return checks


def _print_dep_table(checks: dict[str, bool]) -> None:
    print(_bold("  Dependency Status"))
    print(_dim("  " + "─" * 44))
    labels = {
        "requests":           "HTTP Client / AI APIs [required]",
        "psutil":             "PC Health & Security  [required]",
        "dotenv":             ".env Config Loader    [recommended]",
        "speech_recognition": "STT Engine            [recommended]",
        "pyaudio":            "Microphone I/O        [recommended]",
        "edge_tts":           "Neural TTS            [recommended]",
        "pyttsx3":            "Offline TTS           [optional]",
        "pygame":             "Audio Playback        [optional]",
        "customtkinter":      "GUI Framework         [needed for GUI]",
        "send2trash":         "Safe file delete      [optional]",
    }
    for pkg, label in labels.items():
        status = _green("  ✔") if checks.get(pkg) else _yellow("  ✘")
        print(f"{status}  {label}")
    print(_dim("  " + "─" * 44))
    print()


# ─────────────────────────────────────────────
#  ARGUMENT PARSER
# ─────────────────────────────────────────────

def _parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        prog="aether",
        description="AETHER — Autonomous AI System Agent v2.1.0",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="""
Examples:
  python main.py                   # Voice + GUI window
  python main.py --text --gui      # GUI window, typed commands (no mic needed)
  python main.py --text            # Text-only CLI (no mic, no window)
  python main.py --no-gui          # Voice without window
  python main.py --wake-word       # Require "Hey AETHER" prefix
  python main.py --no-ai           # Rule engine only (AI brain off)
        """,
    )
    parser.add_argument("--text", action="store_true",
                        help="Text-input mode (no microphone / no speech output).")
    parser.add_argument("--gui", action="store_true",
                        help="Open the GUI window even in --text mode.")
    parser.add_argument("--no-gui", action="store_true",
                        help="Suppress the GUI window.")
    parser.add_argument("--wake-word", action="store_true",
                        help='Require the wake word "Hey AETHER" before each spoken command.')
    parser.add_argument("--no-ai", action="store_true",
                        help="Switch the AI brain off (use the offline rule engine only).")
    parser.add_argument("--user", type=str, default=None,
                        help="Override user name (e.g. --user Hamza).")
    parser.add_argument("--lang", type=str, default=None,
                        choices=["en-US", "en-GB", "ur-PK", "hi-IN"],
                        help="Primary STT language (default: from preferences / .env).")
    return parser.parse_args()


# ─────────────────────────────────────────────
#  FAREWELL DETECTION  (whole-utterance match only)
# ─────────────────────────────────────────────

_FAREWELL_RE = re.compile(
    r"^\W*(?:please\s+)?(?:exit|quit|bye|goodbye|shutdown aether|shut down aether|"
    r"band karo|alvida|khuda hafiz|allah hafiz)(?:\s+aether)?\W*$",
    re.IGNORECASE,
)


def _is_farewell(text: str) -> bool:
    """'exit' / 'bye' / 'khuda hafiz' — but NOT 'it is quite hot' or 'close chrome'."""
    return bool(_FAREWELL_RE.match(text.strip()))


# ─────────────────────────────────────────────
#  AETHER MAIN  (orchestrator)
# ─────────────────────────────────────────────

class AetherMain:
    """
    Top-level orchestrator.

    Lifecycle:
        AetherMain() → run() → [life loop] → shutdown()
    """

    def __init__(self, args: argparse.Namespace):
        self.args       = args
        self._shutdown  = threading.Event()
        self._watchdog_thread: Optional[threading.Thread] = None
        self._brain_threads: list[threading.Thread] = []
        self._kernel:   Optional[AetherKernel]  = None
        self._brain     = None
        self._voice     = None

        self._use_voice = not args.text
        self._use_gui   = (not args.no_gui) and (not args.text or args.gui)

        # Install signal handlers early (main thread)
        signal.signal(signal.SIGINT,  self._handle_signal)
        signal.signal(signal.SIGTERM, self._handle_signal)
        if hasattr(signal, "SIGHUP"):
            signal.signal(signal.SIGHUP, self._handle_signal)

    # ─────────────────────────────────────────
    #  SIGNAL HANDLING
    # ─────────────────────────────────────────

    def _handle_signal(self, signum: int, frame) -> None:
        sig_name = signal.Signals(signum).name
        log.info(f"Signal received: {sig_name} — initiating graceful shutdown…")
        self._shutdown.set()

    # ─────────────────────────────────────────
    #  INITIALISATION SEQUENCE
    # ─────────────────────────────────────────

    def _init_sequence(self, mode: str) -> None:
        """Structured startup — each stage logs clearly so failures are pinpointed."""
        step = 0

        def stage(name: str) -> None:
            nonlocal step
            step += 1
            log.info(f"[INIT {step:02d}] {name}")
            tag = f"[{step:02d}]"
            print("  " + _dim(tag) + " " + _cyan(name))

        print(_bold("\n  ── Initialisation Sequence ──────────────────"))

        # 01 — Kernel
        stage("Booting kernel…")
        self._kernel = AetherKernel()
        if self.args.user:
            self._kernel.config.user_name = self.args.user
        if self.args.lang:
            self._kernel.config.stt_language = self.args.lang
        if self.args.no_ai:
            self._kernel.config.ai_mode = "off"

        # 02 — Event bus subscriptions (console feedback)
        stage("Wiring event bus…")
        bus = self._kernel.bus
        bus.subscribe(Events.AETHER_THINKING,   self._on_thinking)
        bus.subscribe(Events.AETHER_REPLY,      self._on_reply)
        bus.subscribe(Events.AETHER_SPEAKING,   self._on_speaking)
        bus.subscribe(Events.ACTION_STARTED,    self._on_action_start)
        bus.subscribe(Events.ACTION_COMPLETE,   self._on_action_done)
        bus.subscribe(Events.ACTION_FAILED,     self._on_action_fail)
        bus.subscribe(Events.SYSTEM_ERROR,      self._on_system_error)
        bus.subscribe(Events.AI_STATUS,         self._on_ai_status)
        bus.subscribe(Events.HEALTH_ALERT,      self._on_system_error)
        bus.subscribe(Events.SECURITY_ALERT,    self._on_system_error)
        bus.subscribe(Events.RANSOMWARE_ALERT,  self._on_ransomware_alert)
        bus.subscribe(Events.SHUTDOWN,          self._on_kernel_shutdown)

        # 03 — Brain
        stage("Syncing neural brain…")
        from brain import AetherBrain
        self._brain = AetherBrain(self._kernel)
        try:
            self._brain._get_engine().start_security_services()   # Auto-Lock listens for real alerts (OFF unless enabled)
        except Exception as exc:
            log.warning(f"Security services not started: {exc}")

        # 04 — Voice (unless text-only)
        if self._use_voice:
            stage("Activating voice sensory module…")
            from voice import AetherVoice
            self._voice = AetherVoice(self._kernel)
        else:
            stage("Voice module skipped — text mode active.")

        # 05 — GUI availability (the window itself is created later, on the main thread)
        if self._use_gui:
            stage("Preparing GUI interface…")
            try:
                import customtkinter  # noqa: F401
            except ImportError:
                print(_yellow("      customtkinter is not installed → running without a window.\n"
                              "      Install it with:  pip install customtkinter"))
                log.warning("customtkinter missing — GUI disabled.")
                self._use_gui = False
        else:
            stage("GUI suppressed by flag.")

        # 06 — Watchdog
        stage("Starting kernel watchdog…")
        self._start_watchdog()

        # 07 — Memory snapshot
        stage("Loading memory snapshot…")
        pending = len(self._kernel.memory.pending_tasks())
        log.info(f"Memory loaded — {pending} pending task(s).")

        # 08 — AI brain connectivity check (background — never blocks startup)
        stage("Checking AI brain connection…")
        threading.Thread(target=self._brain.check_ai, name="AETHER-AI-Check", daemon=True).start()

        print(_bold("  ── Ready ─────────────────────────────────────\n"))
        log.info(f"AETHER v{APP_VERSION} initialised in {mode} mode.")

    # ─────────────────────────────────────────
    #  EVENT BUS HANDLERS  (console feedback)
    # ─────────────────────────────────────────

    def _on_thinking(self, data) -> None:
        text = data if isinstance(data, str) else str(data)
        msg = "Thinking about: " + text[:60] + "…"
        print("\n  " + _dim("◈") + " " + _dim(msg))

    def _on_reply(self, data) -> None:
        text = data if isinstance(data, str) else str(data)
        print(f"\n  {_cyan('◆ AETHER')} › {text}\n")

    def _on_speaking(self, data) -> None:
        if isinstance(data, dict):
            lang = data.get("lang", "en")
            print(f"  {_dim('🔊  Speaking')} [{lang}]…", end="\r")
        else:
            print(f"  {_dim('🔊  Speaking')}…", end="\r")

    def _on_action_start(self, data) -> None:
        print(f"  {_yellow('⚡ Action')} › {data}")

    def _on_action_done(self, data) -> None:
        print(f"  {_green('✔ Done')}  › {data}")

    def _on_action_fail(self, data) -> None:
        print(f"  {_red('✘ Failed')} › {data}")

    def _on_system_error(self, data) -> None:
        print(f"\n  {_red('⚠ System Error')} › {data}")

    def _on_ransomware_alert(self, data) -> None:
        summary = data.get("summary", str(data)) if isinstance(data, dict) else str(data)
        if isinstance(data, dict) and data.get("source") == "simulation":
            print(f"\n  {_yellow('🧪 SIMULATION (not a real alert)')} › {summary}")
        else:
            print(f"\n  {_red('⚠ RANSOMWARE ALERT')} › {summary}")

    def _on_ai_status(self, data) -> None:
        if not isinstance(data, dict):
            print(f"  {_red('✘ AI brain')} › {data}")
            return
        line = data.get("line") or ""
        if line and line == getattr(self, "_last_ai_line", None):
            return                                            # nothing visible changed
        self._last_ai_line = line
        if not line:                                          # (older style payload)
            line = f"{data.get('provider')} · {data.get('model')}" if data.get("ok") else data.get("error", "unknown")
        if data.get("local_state") == "loading":
            print(f"  {_dim('◌ AI brain')} › {line}")
        elif data.get("healthy", data.get("ok")):          # "healthy" = the current mode can answer right now
            print(f"  {_green('✔ AI brain')} › {line}")
        else:
            print(f"  {_red('✘ AI brain')} › {line}")
            err = data.get("error") or ""
            if err and data.get("mode") != "off":
                print(_dim(f"      {err[:200]}"))
            print(_dim("      (the rule engine still handles system commands; change the mode with: set ai mode to auto | online | offline)"))

    def _on_kernel_shutdown(self, _) -> None:
        self._shutdown.set()

    # ─────────────────────────────────────────
    #  WATCHDOG THREAD
    # ─────────────────────────────────────────

    def _start_watchdog(self) -> None:
        """Lightweight daemon that monitors kernel health."""
        def _watch():
            import gc
            while not self._shutdown.is_set():
                if self._shutdown.wait(60):
                    break                                   # shutdown requested: do NOT touch the DB again
                try:
                    if self._kernel.memory.is_closed:
                        break
                    gc.collect()
                    pending = len(self._kernel.memory.pending_tasks())
                    log.debug(f"[Watchdog] heartbeat — pending tasks: {pending}")
                except Exception as exc:
                    log.warning(f"[Watchdog] health check error: {exc}")

        self._watchdog_thread = threading.Thread(target=_watch, name="AETHER-Watchdog", daemon=True)
        self._watchdog_thread.start()

    # ─────────────────────────────────────────
    #  COMMAND PROCESSOR  (voice · text · GUI all land here)
    # ─────────────────────────────────────────

    def _process_command(self, text: str) -> bool:
        """
        Non-blocking. Announces the command (GUI shows a "You" bubble), then runs
        brain.process() on its own thread so listeners and the GUI stay responsive.

        Returns True if the input was a farewell (shutdown has been initiated),
        so a calling input loop knows it must NOT prompt again.
        """
        if not text or not text.strip():
            return False
        text = text.strip()

        print(f"\n  {_bold('You')} › {text}")
        self._kernel.bus.publish(Events.USER_SPEECH, text)

        if _is_farewell(text):
            self._initiate_farewell()
            return True

        def _brain_task():
            try:
                response = self._brain.process(text)
                if self._voice and response:
                    from brain import detect_language
                    spoken = getattr(self._brain, "spoken_version", lambda r: r)(response)   # long help lists are summarised
                    self._voice.speak(spoken, detect_language(spoken))
            except Exception as exc:
                log.error(f"Brain task error: {exc}")
                err_msg = f"I ran into an issue: {exc}. Shall we try again?"
                self._kernel.bus.publish(Events.SYSTEM_ERROR, err_msg)
                if self._voice:
                    self._voice.speak(err_msg, "en")

        t = threading.Thread(
            target=_brain_task,
            name=f"AETHER-Brain-{int(time.monotonic() * 1000) % 9999:04d}",
            daemon=True,
        )
        self._brain_threads = [x for x in self._brain_threads if x.is_alive()] + [t]
        t.start()
        return False

    def _initiate_farewell(self) -> None:
        """Say goodbye (non-blocking for the caller), then trigger shutdown."""
        farewell = f"Signing off. It's been a pleasure, {self._kernel.user}. Until we meet again."
        self._kernel.bus.publish(Events.AETHER_REPLY, farewell)

        def _finish():
            try:
                if self._voice:
                    self._voice.speak_blocking(farewell, "en", timeout=10.0)
                else:
                    time.sleep(0.4)          # let the GUI / console show the message
            finally:
                self._shutdown.set()

        threading.Thread(target=_finish, name="AETHER-Farewell", daemon=True).start()

    # ─────────────────────────────────────────
    #  LIFE LOOPS
    # ─────────────────────────────────────────

    def _voice_startup(self) -> None:
        """Worker thread: calibrate the mic, greet, start continuous listening."""
        if not self._voice:
            return
        try:
            log.info("Waiting for voice subsystem calibration…")
            if not self._voice.wait_ready(timeout=15.0):
                log.warning("STT calibration timed out — continuing anyway.")

            greeting = self._kernel.greet()
            self._voice.speak(greeting, "en")

            if self._voice.has_microphone or not self._use_gui:
                # (headless without a mic: voice.py falls back to keyboard input)
                self._voice.listen_continuous(
                    callback=self._process_command,
                    wake_word_required=self.args.wake_word,
                )
            else:
                log.warning("No microphone available — voice input disabled (typing still works).")
                self._kernel.bus.publish(
                    Events.SYSTEM_ERROR,
                    "No microphone detected — voice input is off. You can still type commands.",
                )
        except Exception as exc:
            log.error(f"Voice startup failed: {exc}", exc_info=True)

    def _run_gui_loop(self) -> None:
        """GUI on the MAIN thread (Tkinter requirement); voice runs on a worker."""
        from interface import AetherInterface

        if self._voice:
            threading.Thread(target=self._voice_startup, name="AETHER-VoiceInit", daemon=True).start()

        gui = AetherInterface(
            self._kernel,
            submit_command=self._process_command,
            voice=self._voice,
            brain=self._brain,
            shutdown_event=self._shutdown,
        )
        gui.run()                       # blocks until the window closes / shutdown is set
        self._shutdown.set()

    def _run_voice_loop(self) -> None:
        """Headless voice mode: main thread waits for shutdown."""
        if not self._voice:
            log.error("Voice module not initialised — cannot run voice loop.")
            return

        greeting = self._kernel.greet()
        print(f"\n  {_cyan('◆ AETHER')} › {greeting}\n")
        self._voice_startup()

        tip = _dim("Tip:")
        if self.args.wake_word:
            hint = "  " + tip + " Say " + _cyan('"Hey AETHER"') + " followed by your command."
        else:
            hint = "  " + tip + " Speak naturally. Say " + _cyan('"exit"') + " to quit."
        print(hint)
        print()

        while not self._shutdown.is_set():
            self._shutdown.wait(timeout=0.5)

    def _run_text_loop(self) -> None:
        """Text-input life loop — no microphone required."""
        greeting = self._kernel.greet()
        print(f"\n  {_cyan('◆ AETHER')} › {greeting}\n")
        print(f"  {_dim('Tip:')} Type your command and press Enter. Type {_cyan('exit')} to quit.\n")

        while not self._shutdown.is_set():
            try:
                user_input = input("  " + _bold(_cyan("You")) + " › ").strip()
            except (EOFError, KeyboardInterrupt):
                print()
                self._shutdown.set()
                break

            if not user_input:
                continue

            if self._process_command(user_input):
                # Farewell: do not show another prompt. Wait for the farewell
                # thread to finish and set the shutdown flag (bounded wait).
                self._shutdown.wait(timeout=15.0)
                break
            time.sleep(0.3)          # let the brain thread print before the next prompt

    # ─────────────────────────────────────────
    #  SHUTDOWN
    # ─────────────────────────────────────────

    def _shutdown_sequence(self) -> None:
        """Ordered teardown — reverse of init order. Always called, even after exceptions."""
        print(f"\n  {_yellow('⏻')}  Shutdown sequence initiated…")

        # Stop everything that may still use the database BEFORE it is closed.
        self._shutdown.set()
        current = threading.current_thread()
        for th in [self._watchdog_thread, *self._brain_threads]:
            if th is not None and th is not current and th.is_alive():
                th.join(timeout=3.0)

        if self._voice:
            try:
                self._voice.shutdown()
                print(f"  {_green('✔')}  Voice subsystem offline.")
            except Exception as exc:
                log.warning(f"Voice shutdown error: {exc}")

        if self._brain:
            try:
                self._brain.shutdown_ai()                     # stop the local llama.cpp process; free its RAM
            except Exception as exc:
                log.warning(f"Local AI shutdown error: {exc}")
            eng = getattr(self._brain, "_engine", None)
            if eng is not None:
                try:
                    if getattr(eng, "_autolock", None):
                        eng._autolock.shutdown()              # a pending lock must never fire after exit
                    if getattr(eng, "_ransomware", None):
                        eng._ransomware.stop_monitoring()
                    if getattr(eng, "_backup", None):
                        eng._backup.stop_scheduled_backup()
                except Exception as exc:
                    log.debug(f"Background subsystem teardown warning: {exc}")
            log.info("Brain de-referenced.")

        if self._kernel:
            try:
                self._kernel.shutdown()
                print(f"  {_green('✔')}  Kernel offline. Memory committed.")
            except Exception as exc:
                log.warning(f"Kernel shutdown error: {exc}")

        print("\n  " + _cyan(_bold("AETHER terminated cleanly.")) + "\n")

    # ─────────────────────────────────────────
    #  PUBLIC ENTRY POINT
    # ─────────────────────────────────────────

    def run(self) -> int:
        """Main entry point. Returns exit code (0 = success, 1 = error)."""
        args = self.args
        if args.text and self._use_gui:
            mode = "GUI + typed input"
        elif args.text:
            mode = "Text-Only CLI"
        elif self._use_gui:
            mode = "Voice + GUI"
        else:
            mode = "Voice Headless"

        _print_banner(mode)

        checks = _check_dependencies()
        _print_dep_table(checks)

        if not checks.get("requests"):
            print(_red("  ✘ Critical dependency missing. Run: pip install requests"))
            return 1

        if self._use_voice and not checks.get("speech_recognition"):
            print(_yellow(
                "  ⚠  SpeechRecognition not installed — voice input unavailable.\n"
                "     pip install SpeechRecognition pyaudio\n"
            ))

        try:
            self._init_sequence(mode)

            if self._use_gui:
                self._run_gui_loop()
            elif args.text:
                self._run_text_loop()
            else:
                self._run_voice_loop()

        except KeyboardInterrupt:
            print(f"\n  {_yellow('KeyboardInterrupt')} — shutting down.")
        except Exception as exc:
            log.critical(f"Unhandled exception in main loop: {exc}", exc_info=True)
            print(f"\n  {_red('✘ Fatal error:')} {exc}")
            return 1
        finally:
            self._shutdown_sequence()

        return 0


# ─────────────────────────────────────────────
#  ENTRY POINT
# ─────────────────────────────────────────────

def main() -> None:
    # ── Load .env FIRST — before AetherKernel or any os.getenv() call ─────────
    from env_loader import load_env
    load_env()

    args     = _parse_args()
    aether   = AetherMain(args)
    sys.exit(aether.run())


if __name__ == "__main__":
    main()
