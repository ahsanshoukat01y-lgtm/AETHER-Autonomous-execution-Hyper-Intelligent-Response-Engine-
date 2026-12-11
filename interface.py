"""
AETHER - Autonomous Execution & Hyper-Intelligent Response Engine
interface.py — CustomTkinter GUI (dark "arc-reactor" theme)

What it gives you
─────────────────
• Chat window  : your commands (typed or spoken) and AETHER's replies, live
• Status orb   : IDLE / LISTENING / THINKING / SPEAKING (animated)
• Input bar    : type a command and press Enter  (↑ / ↓ = command history)
• AI brain     : header chip + sidebar status show what is REALLY answering; the sidebar
                 selector picks AUTO (cloud first, local AI as backup), ONLINE (cloud only)
                 or OFFLINE (local AI only). The choice is saved.
• Sidebar      : one-click quick actions, microphone / voice-reply switches, the AI mode
                 selector, brain + API status, pending tasks
• Settings     : name, speech language, personality — saved to preferences.json

Threading
─────────
Tkinter must be driven from ONE thread. The EventBus delivers events on worker
threads, so every handler here only drops the event into a thread-safe queue;
`_poll()` (running on the Tk main loop) drains it and updates the widgets.

Usage (main.py does this for you):
    gui = AetherInterface(kernel, submit_command=fn, voice=voice, brain=brain,
                          shutdown_event=event)
    gui.run()          # blocks until the window is closed

Requires:  pip install customtkinter
Python  : 3.10+
"""

from __future__ import annotations

import queue
import threading
import tkinter as tk
from datetime import datetime
from typing import Callable, Optional

import customtkinter as ctk  # ImportError here → main.py falls back to headless

from core import APP_NAME, APP_VERSION, AetherKernel, Events, log

# ─────────────────────────────────────────────
#  THEME
# ─────────────────────────────────────────────

AI_MODE_LABELS = ("AUTO", "ONLINE", "OFFLINE")      # selector order; the brain stores them lower-case

BG        = "#070b14"     # window
PANEL     = "#0d1424"     # sidebar / header
CARD      = "#111b30"     # cards, inputs
BORDER    = "#1c2a47"
TXT       = "#d6e4ff"
TXT_DIM   = "#7a8aa8"
CYAN      = "#22d3ee"
BLUE      = "#3b82f6"
GREEN     = "#34d399"
AMBER     = "#fbbf24"
RED       = "#f87171"
VIOLET    = "#a78bfa"

STATE_STYLE = {
    "idle":      ("ONLINE",    GREEN),
    "listening": ("LISTENING", CYAN),
    "thinking":  ("THINKING",  AMBER),
    "speaking":  ("SPEAKING",  VIOLET),
    "offline":   ("OFFLINE",   RED),
}

QUICK_ACTIONS: list[tuple[str, str]] = [
    ("PC Health",        "check my pc health"),
    ("Security Scan",    "run security scan"),
    ("Open Downloads",   "open downloads folder"),
    ("Storage",          "analyze disk storage"),
    ("Processes",        "list processes"),
    ("Daily Summary",    "show daily summary"),
    ("Volume  +",        "volume up"),
    ("Mute",             "mute"),
]


def _safe_text(text: str) -> str:
    """Tk 8.6 on Windows can choke on characters above U+FFFF (e.g. emoji) — swap them."""
    text = text.replace("📁", "▸").replace("📄", "·")
    return "".join(ch if ord(ch) <= 0xFFFF else "▪" for ch in text)


def _blend(c1: str, c2: str, t: float) -> str:
    """Linear blend of two #rrggbb colours (t=0 → c1, t=1 → c2)."""
    a = [int(c1[i:i + 2], 16) for i in (1, 3, 5)]
    b = [int(c2[i:i + 2], 16) for i in (1, 3, 5)]
    return "#%02x%02x%02x" % tuple(int(a[i] + (b[i] - a[i]) * t) for i in range(3))


# ─────────────────────────────────────────────
#  INTERFACE
# ─────────────────────────────────────────────

class AetherInterface:
    """Main AETHER window. Call run() to start the Tk main loop (main thread only)."""

    _EVENTS = (
        Events.USER_SPEECH, Events.AETHER_THINKING, Events.AETHER_REPLY,
        Events.AETHER_SPEAKING, Events.AETHER_DONE,
        Events.LISTENING_START, Events.LISTENING_STOP,
        Events.ACTION_STARTED, Events.ACTION_COMPLETE, Events.ACTION_FAILED,
        Events.SYSTEM_ERROR, Events.AI_STATUS,
        Events.HEALTH_ALERT, Events.SECURITY_ALERT, Events.RANSOMWARE_ALERT,
        Events.BACKUP_COMPLETE, Events.SHUTDOWN,
    )

    def __init__(
        self,
        kernel: AetherKernel,
        submit_command: Optional[Callable[[str], None]] = None,
        voice=None,
        brain=None,
        shutdown_event: Optional[threading.Event] = None,
    ):
        self.kernel          = kernel
        self.cfg             = kernel.config
        self.voice           = voice
        self.brain           = brain
        self._shutdown_event = shutdown_event or threading.Event()
        self._submit_fn      = submit_command or self._default_submit

        # thread-safe bridge: EventBus threads → Tk thread
        self._events: "queue.Queue[tuple[str, object]]" = queue.Queue()
        self._handlers: list[tuple[str, Callable]] = []

        # state flags
        self._thinking  = False
        self._speaking  = False
        self._listening = False
        self._closing   = False
        self._mic_ready = False
        self._ai_state  = ("checking", "checking AI brain…")   # (ok|fail|off|checking, text)
        self._phase     = 0.0
        self._history: list[str] = []
        self._hist_idx  = 0
        self._settings_win: Optional[ctk.CTkToplevel] = None
        self._dashboard_win: Optional[ctk.CTkToplevel] = None
        self._health_snap: dict[str, float] = {"cpu": 0.0, "ram": 0.0, "disk": 0.0}
        self._health_tick_count: int = 0

        ctk.set_appearance_mode("dark")
        ctk.set_default_color_theme("dark-blue")

        self.root = ctk.CTk()
        self.root.title(f"{APP_NAME}  ·  v{APP_VERSION}")
        self.root.geometry("1120x740")
        self.root.minsize(940, 600)
        self.root.configure(fg_color=BG)
        self.root.protocol("WM_DELETE_WINDOW", self._on_close)

        self._f_title = ctk.CTkFont(family="Segoe UI Semibold", size=22)
        self._f_head  = ctk.CTkFont(family="Segoe UI Semibold", size=12)
        self._f_body  = ctk.CTkFont(family="Segoe UI", size=14)
        self._f_small = ctk.CTkFont(family="Segoe UI", size=11)
        self._f_mono  = ctk.CTkFont(family="Consolas", size=13)

        self._build_header()
        self._build_sidebar()
        self._build_chat()
        self._build_input()

        self._subscribe()
        self._welcome()

        self.root.after(60, self._poll)
        self.root.after(50, self._animate)
        self.root.after(1000, self._tick_slow)
        self.root.after(200, lambda: self.entry.focus())

    # ═════════════════════════════════════════
    #  BUILD — HEADER
    # ═════════════════════════════════════════

    def _build_header(self) -> None:
        self.root.grid_columnconfigure(1, weight=1)
        self.root.grid_rowconfigure(1, weight=1)

        header = ctk.CTkFrame(self.root, fg_color=PANEL, corner_radius=0, height=72)
        header.grid(row=0, column=0, columnspan=2, sticky="ew")
        header.grid_propagate(False)
        header.grid_columnconfigure(2, weight=1)

        self.orb = tk.Canvas(header, width=52, height=52, bg=PANEL, highlightthickness=0)
        self.orb.grid(row=0, column=0, rowspan=2, padx=(18, 10), pady=10)
        self._orb_ring  = self.orb.create_oval(4, 4, 48, 48, outline=CYAN, width=2)
        self._orb_mid   = self.orb.create_oval(14, 14, 38, 38, outline=CYAN, width=1)
        self._orb_core  = self.orb.create_oval(21, 21, 31, 31, fill=CYAN, outline="")

        ctk.CTkLabel(header, text=APP_NAME, font=self._f_title, text_color=TXT)\
            .grid(row=0, column=1, sticky="sw", pady=(12, 0))
        ctk.CTkLabel(header, text="Autonomous Execution & Hyper-Intelligent Response Engine",
                     font=self._f_small, text_color=TXT_DIM)\
            .grid(row=1, column=1, sticky="nw", pady=(0, 10))

        self.ai_chip = ctk.CTkLabel(header, text="AI · checking…", font=self._f_small, text_color=AMBER,
                                    fg_color=CARD, corner_radius=10, padx=12, pady=4)
        self.ai_chip.grid(row=0, column=2, rowspan=2, sticky="e", padx=(0, 18))

        self.status_label = ctk.CTkLabel(header, text="● ONLINE", font=self._f_head, text_color=GREEN)
        self.status_label.grid(row=0, column=3, sticky="se", padx=(0, 22), pady=(14, 0))
        self.clock_label = ctk.CTkLabel(header, text="", font=self._f_small, text_color=TXT_DIM)
        self.clock_label.grid(row=1, column=3, sticky="ne", padx=(0, 22), pady=(0, 10))

    # ═════════════════════════════════════════
    #  BUILD — SIDEBAR
    # ═════════════════════════════════════════

    def _section(self, parent, title: str, row: int) -> None:
        ctk.CTkLabel(parent, text=title, font=self._f_head, text_color=TXT_DIM, anchor="w")\
            .grid(row=row, column=0, sticky="ew", padx=16, pady=(14, 4))

    def _build_sidebar(self) -> None:
        side = ctk.CTkFrame(self.root, fg_color=PANEL, corner_radius=0, width=270)
        side.grid(row=1, column=0, sticky="ns")
        side.grid_propagate(False)
        side.grid_columnconfigure(0, weight=1)
        self.sidebar = side

        # Quick actions (2 columns)
        self._section(side, "QUICK ACTIONS", 0)
        grid = ctk.CTkFrame(side, fg_color="transparent")
        grid.grid(row=1, column=0, sticky="ew", padx=12)
        grid.grid_columnconfigure((0, 1), weight=1, uniform="qa")
        for i, (label, command) in enumerate(QUICK_ACTIONS):
            btn = ctk.CTkButton(
                grid, text=label, height=32, corner_radius=8, font=self._f_small,
                fg_color=CARD, hover_color=BORDER, text_color=TXT,
                border_width=1, border_color=BORDER,
                command=lambda c=command: self.send(c),
            )
            btn.grid(row=i // 2, column=i % 2, sticky="ew", padx=4, pady=3)

        # Controls
        self._section(side, "CONTROLS", 2)
        controls = ctk.CTkFrame(side, fg_color="transparent")
        controls.grid(row=3, column=0, sticky="ew", padx=16)

        self.mic_switch = ctk.CTkSwitch(controls, text="Microphone", font=self._f_body,
                                        progress_color=CYAN, command=self._toggle_mic)
        self.mic_switch.grid(row=0, column=0, sticky="w", pady=4)
        self.tts_switch = ctk.CTkSwitch(controls, text="Voice replies", font=self._f_body,
                                        progress_color=VIOLET, command=self._toggle_tts)
        self.tts_switch.grid(row=1, column=0, sticky="w", pady=4)
        ctk.CTkLabel(controls, text="AI brain", font=self._f_body, text_color=TXT)\
            .grid(row=2, column=0, sticky="w", pady=(8, 2))
        self.ai_mode_selector = ctk.CTkSegmentedButton(
            controls, values=list(AI_MODE_LABELS), command=self._on_mode_selected, font=self._f_small,
            selected_color=CYAN, selected_hover_color=CYAN, unselected_color=CARD,
            unselected_hover_color=BORDER, text_color=TXT)
        self.ai_mode_selector.grid(row=3, column=0, sticky="ew", pady=2)
        self.ai_status_lbl = ctk.CTkLabel(controls, text="checking AI brain…", font=self._f_small,
                                          text_color=AMBER, wraplength=230, justify="left", anchor="w")
        self.ai_status_lbl.grid(row=4, column=0, sticky="ew", pady=(2, 6))
        if self.brain is None:
            self.ai_mode_selector.configure(state="disabled")
        else:
            self._apply_ai_snapshot(self.brain.ai_status_snapshot(), announce=False)

        if self.voice is not None and self.voice.has_microphone:
            self.mic_switch.select()
        else:
            self.mic_switch.configure(state="disabled")
        if self.voice is not None and self.voice.speech_enabled:
            self.tts_switch.select()
        else:
            self.tts_switch.configure(state="disabled")

        # Brain / system status
        self._section(side, "SYSTEM", 4)
        self.sys_label = ctk.CTkLabel(side, text="", font=self._f_small, text_color=TXT,
                                      anchor="w", justify="left", wraplength=235)
        self.sys_label.grid(row=5, column=0, sticky="ew", padx=16)

        # Tasks
        self._section(side, "PENDING TASKS", 6)
        self.tasks_box = ctk.CTkTextbox(side, height=110, fg_color=CARD, text_color=TXT,
                                        font=self._f_small, border_width=1, border_color=BORDER,
                                        corner_radius=8, wrap="word")
        self.tasks_box.grid(row=7, column=0, sticky="ew", padx=16)
        self.tasks_box.configure(state="disabled")

        # Bottom buttons
        bottom = ctk.CTkFrame(side, fg_color="transparent")
        bottom.grid(row=8, column=0, sticky="ew", padx=12, pady=(10, 12))
        bottom.grid_columnconfigure((0, 1, 2), weight=1, uniform="bb")
        ctk.CTkButton(bottom, text="Dashboard", height=32, corner_radius=8, font=self._f_small,
                      fg_color=CYAN, hover_color="#06b6d4", text_color="#04202a", command=self._open_dashboard)\
            .grid(row=0, column=0, sticky="ew", padx=3)
        ctk.CTkButton(bottom, text="Settings", height=32, corner_radius=8, font=self._f_small,
                      fg_color=BLUE, hover_color="#2563eb", command=self._open_settings)\
            .grid(row=0, column=1, sticky="ew", padx=3)
        ctk.CTkButton(bottom, text="Clear", height=32, corner_radius=8, font=self._f_small,
                      fg_color=CARD, hover_color=BORDER, text_color=TXT,
                      border_width=1, border_color=BORDER, command=self._clear_chat)\
            .grid(row=0, column=2, sticky="ew", padx=3)

        self._refresh_system_panel()
        self._refresh_tasks()

    # ═════════════════════════════════════════
    #  BUILD — CHAT + INPUT
    # ═════════════════════════════════════════

    def _build_chat(self) -> None:
        wrap = ctk.CTkFrame(self.root, fg_color=BG, corner_radius=0)
        wrap.grid(row=1, column=1, sticky="nsew", padx=(14, 14), pady=(14, 6))
        wrap.grid_columnconfigure(0, weight=1)
        wrap.grid_rowconfigure(0, weight=1)

        self.chat = ctk.CTkTextbox(
            wrap, wrap="word", fg_color=CARD, text_color=TXT, font=self._f_body,
            border_width=1, border_color=BORDER, corner_radius=12,
            scrollbar_button_color=BORDER, scrollbar_button_hover_color=TXT_DIM,
        )
        self.chat.grid(row=0, column=0, sticky="nsew")

        tags = {
            "user_hdr":   dict(foreground=BLUE,    spacing1=8, lmargin1=14, lmargin2=14),
            "user":       dict(foreground=TXT,     lmargin1=14, lmargin2=14, rmargin=14),
            "aether_hdr": dict(foreground=CYAN,    spacing1=8, lmargin1=14, lmargin2=14),
            "aether":     dict(foreground=TXT,     lmargin1=14, lmargin2=14, rmargin=14),
            "action":     dict(foreground=AMBER,   lmargin1=14, lmargin2=14),
            "error":      dict(foreground=RED,     lmargin1=14, lmargin2=14, rmargin=14),
            "system":     dict(foreground=TXT_DIM, lmargin1=14, lmargin2=14, rmargin=14),
        }
        for name, opts in tags.items():          # (no 'font' option — CTkTextbox forbids it)
            self.chat.tag_config(name, **opts)
        self.chat.configure(state="disabled")

    def _build_input(self) -> None:
        bar = ctk.CTkFrame(self.root, fg_color=BG, corner_radius=0)
        bar.grid(row=2, column=0, columnspan=2, sticky="ew", padx=14, pady=(0, 14))
        bar.grid_columnconfigure(0, weight=1)

        self.entry = ctk.CTkEntry(
            bar, height=46, corner_radius=12, font=self._f_body, fg_color=CARD,
            border_color=BORDER, text_color=TXT,
            placeholder_text="Type a command or question…   (Enter = send,  ↑/↓ = history)",
        )
        self.entry.grid(row=0, column=0, sticky="ew", padx=(0, 10))
        self.entry.bind("<Return>", lambda _e: self._on_enter())
        self.entry.bind("<Up>",     lambda _e: self._history_move(-1))
        self.entry.bind("<Down>",   lambda _e: self._history_move(+1))

        ctk.CTkButton(bar, text="Send  ➤", width=110, height=46, corner_radius=12, font=self._f_head,
                      fg_color=CYAN, hover_color="#06b6d4", text_color="#04202a",
                      command=self._on_enter).grid(row=0, column=1)

    # ═════════════════════════════════════════
    #  EVENT BUS ⇄ TK BRIDGE
    # ═════════════════════════════════════════

    def _subscribe(self) -> None:
        for ev in self._EVENTS:
            handler = (lambda data, _ev=ev: self._events.put((_ev, data)))
            self.kernel.bus.subscribe(ev, handler)
            self._handlers.append((ev, handler))

    def _unsubscribe(self) -> None:
        for ev, handler in self._handlers:
            try:
                self.kernel.bus.unsubscribe(ev, handler)
            except Exception:
                pass
        self._handlers.clear()

    def _poll(self) -> None:
        """Runs on the Tk thread: drain the event queue, honour shutdown requests."""
        if self._closing:
            return
        try:
            while True:
                ev, data = self._events.get_nowait()
                self._handle_event(ev, data)
        except queue.Empty:
            pass
        except Exception as exc:                     # a bad event must never kill the UI loop
            log.error(f"GUI event error: {exc}", exc_info=True)

        if self._shutdown_event.is_set():
            self._close_window()
            return
        self.root.after(60, self._poll)

    def _handle_event(self, ev: str, data) -> None:
        if ev == Events.USER_SPEECH:
            self._append("You", str(data), "user")
        elif ev == Events.AETHER_THINKING:
            self._thinking = True
        elif ev == Events.AETHER_REPLY:
            self._thinking = False
            self._append("AETHER", str(data), "aether")
            self._refresh_tasks()
        elif ev == Events.AETHER_SPEAKING:
            self._speaking = True
        elif ev == Events.AETHER_DONE:
            self._speaking = False
        elif ev == Events.LISTENING_START:
            self._listening = True
        elif ev == Events.LISTENING_STOP:
            self._listening = False
        elif ev == Events.ACTION_STARTED:
            self._append_line(f"⚡ {data}", "action")
        elif ev == Events.ACTION_COMPLETE:
            self._append_line(f"✔ {data}", "action")
        elif ev == Events.ACTION_FAILED:
            self._append_line(f"✘ {data}", "error")
        elif ev == Events.SYSTEM_ERROR:
            self._thinking = False
            self._append_line(f"⚠ {data}", "error")
        elif ev == Events.AI_STATUS:
            self._on_ai_status(data)
        elif ev == Events.HEALTH_ALERT:
            msg = "; ".join(data) if isinstance(data, list) else str(data)
            self._append_line(f"⚠ Health Alert: {msg}", "error")
        elif ev == Events.SECURITY_ALERT:
            self._append_line(f"⚠ Security Alert: {data}", "error")
        elif ev == Events.RANSOMWARE_ALERT:
            summary = data.get("summary", str(data)) if isinstance(data, dict) else str(data)
            if isinstance(data, dict) and data.get("source") == "simulation":
                self._append_line(f"🧪 SIMULATION (not a real alert): {summary}", "action")
            else:
                self._append_line(f"⚠ RANSOMWARE ALERT: {summary}", "error")
        elif ev == Events.BACKUP_COMPLETE:
            bid = data.get("backup_id", str(data)) if isinstance(data, dict) else str(data)
            self._append_line(f"✔ Backup complete: {bid}", "action")
        elif ev == Events.SHUTDOWN:
            self._shutdown_event.set()
        self._refresh_status()

    # ═════════════════════════════════════════
    #  CHAT HELPERS
    # ═════════════════════════════════════════

    def _append(self, who: str, text: str, kind: str) -> None:
        stamp = datetime.now().strftime("%H:%M")
        self.chat.configure(state="normal")
        self.chat.insert("end", f"{who}  ·  {stamp}\n", f"{kind}_hdr")
        self.chat.insert("end", _safe_text(text).strip() + "\n\n", kind)
        self.chat.configure(state="disabled")
        self.chat.see("end")

    def _append_line(self, text: str, tag: str) -> None:
        self.chat.configure(state="normal")
        self.chat.insert("end", _safe_text(text).strip() + "\n", tag)
        self.chat.configure(state="disabled")
        self.chat.see("end")

    def _clear_chat(self) -> None:
        self.chat.configure(state="normal")
        self.chat.delete("1.0", "end")
        self.chat.configure(state="disabled")

    def _welcome(self) -> None:
        self._append("AETHER", self.kernel.greet(), "aether")
        if not self._available_providers():
            self._append_line(
                "No AI provider key found — chat answers are offline. System commands "
                "(open apps, volume, files…) still work. Add a key to .env to enable the AI brain.",
                "system",
            )

    # ═════════════════════════════════════════
    #  USER INPUT
    # ═════════════════════════════════════════

    def _on_enter(self) -> None:
        text = self.entry.get().strip()
        if text:
            self.send(text)
            self.entry.delete(0, "end")

    def send(self, text: str) -> None:
        """Submit a command (also used by the quick-action buttons)."""
        text = text.strip()
        if not text:
            return
        if not self._history or self._history[-1] != text:
            self._history.append(text)
        self._hist_idx = len(self._history)
        try:
            self._submit_fn(text)          # main.py: shows the "You" bubble via USER_SPEECH
        except Exception as exc:
            log.error(f"GUI submit failed: {exc}")
            self._append_line(f"⚠ Could not send command: {exc}", "error")

    def _default_submit(self, text: str) -> None:
        """Fallback when the GUI runs stand-alone (no main.py): run the brain ourselves."""
        self.kernel.bus.publish(Events.USER_SPEECH, text)

        def work() -> None:
            try:
                if self.brain is None:
                    from brain import AetherBrain
                    self.brain = AetherBrain(self.kernel)
                self.brain.process(text)
            except Exception as exc:
                self.kernel.bus.publish(Events.SYSTEM_ERROR, str(exc))

        threading.Thread(target=work, name="AETHER-GUI-Brain", daemon=True).start()

    def _history_move(self, step: int) -> None:
        if not self._history:
            return
        self._hist_idx = max(0, min(len(self._history), self._hist_idx + step))
        self.entry.delete(0, "end")
        if self._hist_idx < len(self._history):
            self.entry.insert(0, self._history[self._hist_idx])

    # ═════════════════════════════════════════
    #  SIDEBAR ACTIONS
    # ═════════════════════════════════════════

    def _toggle_mic(self) -> None:
        if self.voice is None:
            return
        if self.mic_switch.get():
            self.voice.unmute()
        else:
            self.voice.mute()
            self._listening = False
        self._refresh_status()

    def _toggle_tts(self) -> None:
        if self.voice is not None:
            self.voice.set_speech_enabled(bool(self.tts_switch.get()))

    def _on_mode_selected(self, value: str) -> None:
        """Sidebar selector clicked: AUTO / ONLINE / OFFLINE. The brain validates, saves and prepares the local model."""
        if self.brain is None:
            return
        try:
            mode = self.brain.set_ai_mode(str(value).lower())
        except ValueError as exc:
            self._append_line(f"✘ {exc}", "error")
            self._select_mode(self.brain.ai_mode)
            return
        self._ai_state = ("checking", f"{mode.upper()} — checking…")
        self._refresh_ai_chip()
        self._append_line(f"AI mode set to {mode.upper()} (saved).", "system")
        threading.Thread(target=self.brain.check_ai, name="AETHER-AI-Check", daemon=True).start()

    def _select_mode(self, mode: str) -> None:
        """Keep the selector in step with the brain (also when the mode is changed by a typed/voice command)."""
        label = str(mode).upper()
        if label in AI_MODE_LABELS:
            if self.ai_mode_selector.get() != label:
                self.ai_mode_selector.set(label)
        else:                                                 # rules-only (--no-ai): no segment is active
            self.ai_mode_selector.set("")

    def _on_ai_status(self, data) -> None:
        if not isinstance(data, dict):
            data = {"mode": "", "line": str(data), "ok": False, "error": str(data)}
        self._apply_ai_snapshot(data, announce=True)

    def _apply_ai_snapshot(self, data: dict, announce: bool) -> None:
        """Show exactly what the brain reports — the GUI never invents status text."""
        mode = str(data.get("mode") or "")
        line = str(data.get("line") or data.get("error") or "AI brain status unknown")
        if mode == "off":
            state = "off"
        elif data.get("local_state") == "loading":
            state = "checking"
        elif data.get("fallback"):
            state = "warn"                                    # working, but not on the first-choice brain
        elif data.get("healthy", data.get("ok")):
            state = "ok"
        else:
            state = "fail"
        self._ai_state = (state, line)
        self._select_mode(mode)
        color = {"ok": GREEN, "warn": AMBER, "fail": RED, "off": TXT_DIM, "checking": AMBER}[state]
        self.ai_status_lbl.configure(text=line, text_color=color)
        self._refresh_ai_chip()
        if announce and line != getattr(self, "_last_ai_line", None):
            self._last_ai_line = line
            if state == "fail":
                err = str(data.get("error") or "")
                extra = f"\n   {err[:250]}" if err and err not in line else ""
                self._append_line(f"✘ {line}{extra}\n   System commands still work through the rule engine. "
                                  "Pick another mode in the sidebar, or say: ai status", "error")
            else:
                self._append_line(f"AI brain › {line}", "system")
        elif not announce:
            self._last_ai_line = line

    def _refresh_ai_chip(self) -> None:
        state, text = self._ai_state
        color = {"ok": GREEN, "warn": AMBER, "fail": RED, "off": TXT_DIM, "checking": AMBER}[state]
        short = text if len(text) <= 38 else text[:37] + "…"
        self.ai_chip.configure(text=f"AI · {short}", text_color=color)

    def _sync_voice_controls(self) -> None:
        """The mic finishes calibrating a few seconds after the window opens — enable the switch then."""
        if self.voice is None or self._mic_ready or not self.voice.has_microphone:
            return
        self._mic_ready = True
        self.mic_switch.configure(state="normal")
        if not self.voice.is_muted:
            self.mic_switch.select()

    def _available_providers(self) -> list[str]:
        names = []
        if (getattr(self.cfg, "gemini_api_key", "") or "").strip():
            names.append("Gemini")
        if (self.cfg.anthropic_api_key or "").strip():
            names.append("Claude")
        if (self.cfg.openai_api_key or "").strip():
            names.append("OpenAI")
        if (getattr(self.cfg, "deepseek_api_key", "") or "").strip():
            names.append("DeepSeek")
        return names

    def _ai_mode_text(self) -> str:
        if self.brain is None:
            return "—"
        mode = self.brain.ai_mode
        if mode == "off":
            return "RULES ONLY"
        local = getattr(getattr(self.brain, "_local", None), "state", "")
        return mode.upper() if mode == "online" or not local else f"{mode.upper()} (local: {local})"

    def _refresh_system_panel(self) -> None:
        providers = self._available_providers()
        keys = ", ".join(providers) if providers else "none (offline)"
        last = getattr(self.brain, "last_provider", "") if self.brain else ""
        if self.voice is None:
            mic = "voice module off"
        elif not self.voice.has_microphone:
            mic = "not detected"
        else:
            mic = "muted" if self.voice.is_muted else "ready"
        gender = str(getattr(self.cfg, "tts_voice_gender", "male")).lower()
        cpu = self._health_snap.get("cpu", 0.0)
        ram = self._health_snap.get("ram", 0.0)
        disk = self._health_snap.get("disk", 0.0)
        lines = [
            f"User      : {self.kernel.user}",
            f"Keys      : {keys}",
            f"AI mode   : {self._ai_mode_text()}",
            f"Last brain: {last or '—'}",
            f"Mic / TTS : {mic} ({gender})",
            f"Language  : {self.cfg.stt_language}",
            f"PC Health : CPU {cpu:.0f}% · RAM {ram:.0f}% · Disk {disk:.0f}%",
        ]
        self.sys_label.configure(text="\n".join(lines))

    def _refresh_tasks(self) -> None:
        try:
            tasks = self.kernel.memory.pending_tasks()
        except Exception:
            tasks = []
        text = "\n".join(f"• {t['description']}" for t in tasks[:12]) if tasks else "No pending tasks."
        self.tasks_box.configure(state="normal")
        self.tasks_box.delete("1.0", "end")
        self.tasks_box.insert("end", _safe_text(text))
        self.tasks_box.configure(state="disabled")

    # ═════════════════════════════════════════
    #  SETTINGS WINDOW
    # ═════════════════════════════════════════

    def _open_settings(self) -> None:
        if self._settings_win is not None:
            try:
                if self._settings_win.winfo_exists():
                    self._settings_win.lift()
                    self._settings_win.focus_force()
                    return
            except Exception:
                pass

        win = ctk.CTkToplevel(self.root)
        self._settings_win = win
        win.title("AETHER · Settings")
        win.geometry("450x540")
        win.resizable(False, False)
        win.configure(fg_color=PANEL)

        def label(text: str, row: int) -> None:
            ctk.CTkLabel(win, text=text, font=self._f_head, text_color=TXT_DIM, anchor="w")\
                .grid(row=row, column=0, sticky="w", padx=24, pady=(14, 2))

        win.grid_columnconfigure(0, weight=1)

        label("YOUR NAME", 0)
        name_entry = ctk.CTkEntry(win, height=36, fg_color=CARD, border_color=BORDER, font=self._f_body)
        name_entry.grid(row=1, column=0, sticky="ew", padx=24)
        name_entry.insert(0, self.cfg.user_name)

        label("SPEECH RECOGNITION LANGUAGE", 2)
        lang_menu = ctk.CTkOptionMenu(win, values=["en-US", "en-GB", "ur-PK", "hi-IN"], height=36,
                                      fg_color=CARD, button_color=BORDER, font=self._f_body)
        lang_menu.grid(row=3, column=0, sticky="ew", padx=24)
        lang_menu.set(self.cfg.stt_language if self.cfg.stt_language in ("en-US", "en-GB", "ur-PK", "hi-IN") else "en-US")

        label("VOICE GENDER  (Urdu: Asad / Uzma · English)", 4)
        gender_menu = ctk.CTkOptionMenu(win, values=["male", "female"], height=36,
                                        fg_color=CARD, button_color=BORDER, font=self._f_body)
        gender_menu.grid(row=5, column=0, sticky="ew", padx=24)
        cur_gender = str(getattr(self.cfg, "tts_voice_gender", "male")).lower()
        gender_menu.set(cur_gender if cur_gender in ("male", "female") else "male")

        label("PERSONALITY", 6)
        mode_menu = ctk.CTkOptionMenu(win, values=["butler", "casual", "formal"], height=36,
                                      fg_color=CARD, button_color=BORDER, font=self._f_body)
        mode_menu.grid(row=7, column=0, sticky="ew", padx=24)
        mode_menu.set(self.cfg.personality_mode if self.cfg.personality_mode in ("butler", "casual", "formal") else "butler")

        label("AI BRAIN  (edit .env to change)", 8)
        info = (
            f"Primary  : {self.cfg.primary_model}\n"
            f"Fallback : {self.cfg.fallback_model}\n"
            f"DeepSeek : {getattr(self.cfg, 'deepseek_model', '—')}\n"
            f"Keys     : {', '.join(self._available_providers()) or 'none'}"
        )
        ctk.CTkLabel(win, text=info, font=self._f_mono, text_color=TXT, justify="left", anchor="w")\
            .grid(row=9, column=0, sticky="w", padx=24)

        status = ctk.CTkLabel(win, text="", font=self._f_small, text_color=GREEN)
        status.grid(row=10, column=0, pady=(12, 0))

        def save() -> None:
            self.cfg.user_name        = name_entry.get().strip() or self.cfg.user_name
            self.cfg.stt_language     = lang_menu.get()
            self.cfg.personality_mode = mode_menu.get()
            new_gender                = gender_menu.get()
            if self.voice is not None:
                self.voice.set_voice_gender(new_gender)
            else:
                self.cfg.tts_voice_gender = new_gender
            try:
                self.cfg.save()
                status.configure(text="Saved ✔", text_color=GREEN)
            except Exception as exc:
                status.configure(text=f"Could not save: {exc}", text_color=RED)
            self._refresh_system_panel()

        ctk.CTkButton(win, text="Save", height=38, corner_radius=10, font=self._f_head,
                      fg_color=CYAN, hover_color="#06b6d4", text_color="#04202a", command=save)\
            .grid(row=11, column=0, sticky="ew", padx=24, pady=(8, 20))

        win.lift()
        win.focus_force()

    # ═════════════════════════════════════════
    #  SYSTEM DASHBOARD (Health, Security, Apps, Storage, Backup, Coding, Permissions)
    # ═════════════════════════════════════════

    def _open_dashboard(self) -> None:
        if self._dashboard_win is not None:
            try:
                if self._dashboard_win.winfo_exists():
                    self._dashboard_win.lift()
                    self._dashboard_win.focus_force()
                    return
            except Exception:
                pass

        win = ctk.CTkToplevel(self.root)
        self._dashboard_win = win
        win.title("AETHER · Control & Security Dashboard")
        win.geometry("760x540")
        win.configure(fg_color=PANEL)
        win.grid_columnconfigure(0, weight=1)
        win.grid_rowconfigure(1, weight=1)

        ctk.CTkLabel(win, text="AETHER SUBSYSTEM CONTROL CENTER", font=self._f_head, text_color=CYAN)\
            .grid(row=0, column=0, sticky="w", padx=18, pady=(14, 6))

        tabs = ctk.CTkTabview(win, fg_color=BG, segmented_button_fg_color=CARD,
                              segmented_button_selected_color=BLUE)
        tabs.grid(row=1, column=0, sticky="nsew", padx=14, pady=(0, 14))

        tab_specs = [
            ("PC Health", [
                ("Live Health Report", "check my pc health"),
                ("Health History", "show pc health history"),
                ("Top Running Apps", "show app usage"),
            ]),
            ("Security", [
                ("Run Security Scan", "run security scan"),
                ("Ransomware Status", "check ransomware status"),
                ("Safe Ransomware Simulation", "run ransomware simulation"),
                ("Security History", "show security history"),
                ("Auto-Lock Status", "auto lock status"),
            ]),
            ("Storage & Backup", [
                ("Analyze Disk Storage", "analyze disk storage"),
                ("Find Large Files", "find large files"),
                ("Temp Cleanup Preview", "preview temp cleanup"),
                ("List Backups", "list my backups"),
                ("Verify Latest Backup", "verify backup"),
            ]),
            ("Productivity & Code", [
                ("Daily Summary", "show daily summary"),
                ("Pending Tasks", "show my tasks"),
                ("My Notes", "show my notes"),
                ("Analyze Project Code", "analyze project code"),
                ("Permissions & Policies", "show permissions"),
                ("Audit Trail", "show audit log"),
                ("ML Intent Metrics", "evaluate ml intent model"),
            ]),
        ]

        for tab_name, buttons in tab_specs:
            tab = tabs.add(tab_name)
            tab.grid_columnconfigure((0, 1), weight=1)
            for idx, (label, cmd) in enumerate(buttons):
                ctk.CTkButton(
                    tab, text=label, height=38, corner_radius=8, font=self._f_body,
                    fg_color=CARD, hover_color=BORDER, text_color=TXT,
                    border_width=1, border_color=BORDER,
                    command=lambda c=cmd: self.send(c),
                ).grid(row=idx // 2, column=idx % 2, sticky="ew", padx=8, pady=6)

        win.lift()
        win.focus_force()

    # ═════════════════════════════════════════
    #  STATUS + ANIMATION
    # ═════════════════════════════════════════

    def _current_state(self) -> str:
        if self._speaking:
            return "speaking"
        if self._thinking:
            return "thinking"
        if self._listening and not (self.voice is not None and self.voice.is_muted):
            return "listening"
        return "idle"

    def _refresh_status(self) -> None:
        text, color = STATE_STYLE[self._current_state()]
        self.status_label.configure(text=f"● {text}", text_color=color)

    def _animate(self) -> None:
        if self._closing:
            return
        state = self._current_state()
        _, color = STATE_STYLE[state]
        speed = {"idle": 0.05, "listening": 0.12, "thinking": 0.25, "speaking": 0.18}[state]
        self._phase += speed
        import math
        pulse = (math.sin(self._phase) + 1) / 2                  # 0..1
        r_mid = 12 + 3 * pulse
        r_core = 4 + 3 * pulse
        cx = cy = 26
        self.orb.coords(self._orb_mid,  cx - r_mid,  cy - r_mid,  cx + r_mid,  cy + r_mid)
        self.orb.coords(self._orb_core, cx - r_core, cy - r_core, cx + r_core, cy + r_core)
        self.orb.itemconfig(self._orb_ring, outline=color)
        self.orb.itemconfig(self._orb_mid,  outline=_blend(PANEL, color, 0.35 + 0.5 * pulse))
        self.orb.itemconfig(self._orb_core, fill=_blend(PANEL, color, 0.55 + 0.45 * pulse))
        self.root.after(50, self._animate)

    def _refresh_health_async(self) -> None:
        def _sample():
            try:
                import psutil
                from pathlib import Path
                cpu = psutil.cpu_percent(interval=None)
                ram = psutil.virtual_memory().percent
                disk = psutil.disk_usage(Path.home().anchor or str(Path.home())).percent
                self._health_snap = {"cpu": cpu, "ram": ram, "disk": disk}
            except Exception:
                pass
        threading.Thread(target=_sample, name="AETHER-UI-Health", daemon=True).start()

    def _tick_slow(self) -> None:
        if self._closing:
            return
        self.clock_label.configure(text=datetime.now().strftime("%A, %d %B %Y  ·  %H:%M:%S"))
        self._health_tick_count += 1
        if self._health_tick_count % 3 == 1:
            self._refresh_health_async()
        self._sync_voice_controls()
        self._refresh_system_panel()
        self._refresh_tasks()
        self.root.after(1000, self._tick_slow)

    # ═════════════════════════════════════════
    #  LIFECYCLE
    # ═════════════════════════════════════════

    def _on_close(self) -> None:
        """Window X button."""
        self._shutdown_event.set()
        self._close_window()

    def _close_window(self) -> None:
        if self._closing:
            return
        self._closing = True
        self._unsubscribe()
        try:
            self.root.quit()
            self.root.destroy()
        except Exception as exc:
            log.debug(f"GUI close: {exc}")

    def run(self) -> None:
        """Start the Tk main loop (must be called from the main thread)."""
        log.info("GUI main loop starting.")
        try:
            self.root.mainloop()
        finally:
            self._closing = True
            self._unsubscribe()
            log.info("GUI main loop ended.")


# ─────────────────────────────────────────────
#  STAND-ALONE LAUNCH   (python interface.py)
# ─────────────────────────────────────────────

if __name__ == "__main__":
    from env_loader import load_env
    load_env()
    _kernel = AetherKernel()
    _gui = AetherInterface(_kernel)
    try:
        _gui.run()
    finally:
        _kernel.shutdown()
