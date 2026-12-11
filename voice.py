"""
AETHER - Autonomous Execution & Hyper-Intelligent Response Engine
voice.py — Multilingual sensory module: STT (en-US / ur-PK) + TTS (edge-tts / pyttsx3)

Dependency chain (NO circular imports):
    core  ←  voice  ←  main

Install requirements:
    pip install SpeechRecognition pyaudio edge-tts pyttsx3 playsound

Author  : Senior Principal Software Architect
Version : 2.0.0
Python  : 3.12+
"""

from __future__ import annotations

import asyncio
import queue
import re
import sys
import tempfile
import threading
import time
from enum import Enum
from pathlib import Path
from typing import Callable, Optional

# ── STT ───────────────────────────────────────
try:
    import speech_recognition as sr
    _STT_AVAILABLE = True
except ImportError:
    _STT_AVAILABLE = False

# ── TTS primary: edge-tts ─────────────────────
try:
    import edge_tts
    _EDGE_TTS_AVAILABLE = True
except ImportError:
    _EDGE_TTS_AVAILABLE = False

# ── TTS fallback: pyttsx3 ─────────────────────
try:
    import pyttsx3
    _PYTTSX3_AVAILABLE = True
except ImportError:
    _PYTTSX3_AVAILABLE = False

# ── Audio playback for edge-tts output ────────
try:
    import pygame
    pygame.mixer.init()
    _PYGAME_AVAILABLE = True
except Exception:
    _PYGAME_AVAILABLE = False

from core import AetherKernel, Events, log


# ─────────────────────────────────────────────
#  VOICE PROFILES
# ─────────────────────────────────────────────

class VoiceProfile(str, Enum):
    """edge-tts neural voice identifiers."""
    # English — butler-class gravitas
    EN_MALE_GB    = "en-GB-RyanNeural"        # Refined British — default English
    EN_MALE_US    = "en-US-GuyNeural"         # Professional American
    EN_FEMALE_US  = "en-US-JennyNeural"       # Clear US female
    EN_FEMALE_GB  = "en-GB-SoniaNeural"       # British female

    # Urdu (Pakistan)
    UR_MALE_PK    = "ur-PK-AsadNeural"        # Pakistani Urdu male
    UR_FEMALE_PK  = "ur-PK-UzmaNeural"        # Pakistani Urdu female

    # Hindi (fallback for mixed/Hinglish)
    HI_MALE_IN    = "hi-IN-MadhurNeural"
    HI_FEMALE_IN  = "hi-IN-SwaraNeural"


# Language code → (primary_voice, secondary_voice)
_VOICE_MAP: dict[str, tuple[VoiceProfile, VoiceProfile]] = {
    "en":    (VoiceProfile.EN_MALE_GB,   VoiceProfile.EN_FEMALE_US),
    "ur":    (VoiceProfile.UR_MALE_PK,   VoiceProfile.UR_FEMALE_PK),
    "mixed": (VoiceProfile.EN_MALE_US,   VoiceProfile.HI_FEMALE_IN),
    "hi":    (VoiceProfile.HI_MALE_IN,   VoiceProfile.HI_FEMALE_IN),
}

# Google STT language codes
_STT_LANG_MAP: dict[str, list[str]] = {
    "en":    ["en-US", "en-GB"],
    "ur":    ["ur-PK"],
    "mixed": ["en-US", "ur-PK"],
    "hi":    ["hi-IN"],
}

# ─────────────────────────────────────────────
#  WAKE-WORD DEFINITIONS
# ─────────────────────────────────────────────

WAKE_WORDS: set[str] = {
    # English
    "aether", "hey aether", "ok aether", "aether wake up", "activate",
    # Urdu / Hinglish
    "ether", "aetar", "hey aetar", "ay aetar",
}

def _wake_regex() -> "re.Pattern[str]":
    parts = sorted(WAKE_WORDS, key=len, reverse=True)
    return re.compile(r"\b(?:" + "|".join(re.escape(w) for w in parts) + r")\b", re.I)

_WAKE_RE = _wake_regex()

def _contains_wake_word(text: str) -> bool:
    return bool(_WAKE_RE.search(text))

def _strip_wake_word(text: str) -> str:
    """Remove wake words (whole words only) and tidy leftover punctuation."""
    stripped = _WAKE_RE.sub(" ", text)
    return re.sub(r"\s+", " ", stripped).strip(" ,.!?:;-")


# ─────────────────────────────────────────────
#  TTS QUEUE WORKER  (dedicated thread)
# ─────────────────────────────────────────────

class _TTSWorker(threading.Thread):
    """
    Single dedicated daemon thread for all TTS output.
    Prevents concurrent speech and keeps the GIL happy with pyttsx3.
    """

    def __init__(self, cfg, bus=None):
        super().__init__(name="AETHER-TTS", daemon=True)
        self._queue: queue.Queue[tuple[str, str] | None] = queue.Queue()
        self._cfg   = cfg
        self._bus   = bus
        self._engine: Optional[pyttsx3.Engine] = None
        self._speaking = threading.Event()
        self._stop_flag = threading.Event()
        self.last_finished_ts: float = 0.0

    def enqueue(self, text: str, lang: str = "en") -> None:
        """Non-blocking: add text to the TTS queue."""
        self._queue.put((text, lang))

    def is_speaking(self) -> bool:
        return self._speaking.is_set()

    def stop(self) -> None:
        self._stop_flag.set()
        self._queue.put(None)   # poison pill

    def _apply_pyttsx3_gender(self) -> None:
        """Select a matching local SAPI/pyttsx3 voice for male/female preference when available."""
        if not self._engine:
            return
        try:
            voices = self._engine.getProperty("voices") or []
            if not voices:
                return
            gender = str(getattr(self._cfg, "tts_voice_gender", "male")).strip().lower()
            chosen = None
            for v in voices:
                meta = f"{getattr(v, 'name', '')} {getattr(v, 'id', '')} {getattr(v, 'gender', '')}".lower()
                if gender == "female" and any(k in meta for k in ("female", "zira", "hazel", "susan", "uzma", "jenny")):
                    chosen = v.id
                    break
                if gender == "male" and any(k in meta for k in ("male", "david", "mark", "george", "ryan", "asad")):
                    chosen = v.id
                    break
            if chosen is None:
                idx = min(getattr(self._cfg, "tts_voice_index", 0), len(voices) - 1)
                chosen = voices[idx].id
            self._engine.setProperty("voice", chosen)
        except Exception as exc:
            log.debug(f"Could not apply pyttsx3 gender voice: {exc}")

    def run(self) -> None:
        # Initialize offline TTS inside this dedicated thread
        if _PYTTSX3_AVAILABLE:
            try:
                self._engine = pyttsx3.init()
                self._engine.setProperty("rate", self._cfg.tts_rate)
                self._engine.setProperty("volume", self._cfg.tts_volume)
                self._apply_pyttsx3_gender()
                log.info("Offline pyttsx3 voice initialized successfully.")

            except Exception as exc:
                log.error(f"pyttsx3 initialization failed: {exc}")
                self._engine = None

        while not self._stop_flag.is_set():
            try:
                item = self._queue.get(timeout=0.5)
            except queue.Empty:
                continue

            if item is None:
                self._queue.task_done()
                break

            text, lang = item
            self._speaking.set()

            try:
                if _EDGE_TTS_AVAILABLE:
                    try:
                        self._speak_edge(text, lang)
                    except Exception as exc:
                        log.warning(
                            f"Edge TTS failed; switching to offline voice: {exc}"
                        )

                        if self._engine:
                            self._apply_pyttsx3_gender()
                            self._speak_pyttsx3(text)
                        else:
                            print(f"\n[AETHER] {text}\n")

                elif self._engine:
                    self._apply_pyttsx3_gender()
                    self._speak_pyttsx3(text)

                else:
                    print(f"\n[AETHER] {text}\n")

            except Exception as exc:
                log.error(f"TTS error: {exc}")
                print(f"\n[AETHER] {text}\n")

            finally:
                self.last_finished_ts = time.monotonic()
                self._speaking.clear()
                if self._bus is not None:
                    self._bus.publish(Events.AETHER_DONE, text)
                self._queue.task_done()

    # ── edge-tts (async, MP3 → pygame) ────────

    def _speak_edge(self, text: str, lang: str) -> None:
        gender = str(getattr(self._cfg, "tts_voice_gender", "male")).strip().lower()
        voice_profile = _VOICE_MAP.get(lang, _VOICE_MAP["en"])[1 if gender == "female" else 0].value
        try:
            asyncio.run(self._edge_async(text, voice_profile))
        except RuntimeError:
            # asyncio.run() fails if a loop is already running (e.g. in tests)
            loop = asyncio.new_event_loop()
            loop.run_until_complete(self._edge_async(text, voice_profile))
            loop.close()

    @staticmethod
    async def _edge_async(text: str, voice: str) -> None:
        """Generate speech via Microsoft edge-tts and play immediately."""
        with tempfile.NamedTemporaryFile(suffix=".mp3", delete=False) as tmp:
            tmp_path = tmp.name

        try:
            communicate = edge_tts.Communicate(text, voice)
            await communicate.save(tmp_path)
            _TTSWorker._play_audio(tmp_path)
        finally:
            try:
                Path(tmp_path).unlink(missing_ok=True)
            except Exception:
                pass

    @staticmethod
    def _play_audio(path: str) -> None:
        """Play an audio file via pygame (preferred) or fallback system command."""
        if _PYGAME_AVAILABLE:
            try:
                pygame.mixer.music.load(path)
                pygame.mixer.music.play()
                while pygame.mixer.music.get_busy():
                    time.sleep(0.05)
                return
            except Exception as exc:
                log.warning(f"pygame playback failed: {exc}")

        # Platform fallbacks
        import subprocess, platform
        p = platform.system()
        try:
            if p == "Windows":
                # MCI (winmm.dll) plays MP3 natively without requiring .wav conversion
                import ctypes
                winmm = ctypes.windll.winmm
                alias = f"aether_tts_{int(time.monotonic() * 1000)}"
                buf = ctypes.create_unicode_buffer(256)
                err = winmm.mciSendStringW(f'open "{path}" type mpegvideo alias {alias}', buf, 255, 0)
                if err == 0:
                    try:
                        winmm.mciSendStringW(f"play {alias} wait", buf, 255, 0)
                    finally:
                        winmm.mciSendStringW(f"close {alias}", buf, 255, 0)
                    return
                subprocess.run(["powershell", "-c", f"(New-Object Media.SoundPlayer '{path}').PlaySync()"],
                               capture_output=True, timeout=30)
            elif p == "Darwin":
                subprocess.run(["afplay", path], timeout=30)
            else:
                subprocess.run(["mpg123", "-q", path], timeout=30)
        except Exception as exc:
            log.error(f"Audio playback failed: {exc}")

    # ── pyttsx3 ────────────────────────────────

    def _speak_pyttsx3(self, text: str) -> None:
        if self._engine:
            self._engine.say(text)
            self._engine.runAndWait()


# ─────────────────────────────────────────────
#  AETHER VOICE  (main public class)
# ─────────────────────────────────────────────

class AetherVoice:
    """
    Multilingual voice interface for AETHER.

    Responsibilities
    ────────────────
    • STT  : Google Speech Recognition with en-US / ur-PK / Hinglish support.
             Ambient noise calibration runs once at startup.
    • TTS  : edge-tts (online, neural quality) with pyttsx3 offline fallback.
             Output adapts voice profile to detected language.
    • Bus  : Publishes LISTENING_START / LISTENING_STOP / AETHER_SPEAKING / AETHER_DONE.
    • Wake : Optional wake-word gate before processing begins.
    """

    def __init__(self, kernel: AetherKernel):
        self.kernel        = kernel
        self.cfg           = kernel.config
        self.bus           = kernel.bus

        # STT
        self._recognizer:  Optional[sr.Recognizer]  = None
        self._microphone:  Optional[sr.Microphone]  = None
        self._stt_ready    = threading.Event()
        self._calibrated   = False

        # State flags
        self._active       = True
        self._muted        = False          # soft mute (microphone / STT suspended)
        self._tts_enabled  = True           # spoken replies on/off

        # TTS worker
        self._tts          = _TTSWorker(self.cfg, bus=self.bus)
        self._tts.start()

        # Background STT initialisation (non-blocking)
        self._init_thread  = threading.Thread(
            target=self._init_stt,
            name="AETHER-STT-Init",
            daemon=True,
        )
        self._init_thread.start()

        log.info("Voice subsystem constructing…")

    # ─────────────────────────────────────────
    #  INITIALISATION
    # ─────────────────────────────────────────

    def _init_stt(self) -> None:
        """Initialise microphone and calibrate for ambient noise (background thread)."""
        if not _STT_AVAILABLE:
            log.warning("SpeechRecognition not installed — STT disabled.")
            self._stt_ready.set()
            return

        try:
            self._recognizer = sr.Recognizer()
            self._recognizer.energy_threshold        = self.cfg.stt_energy_threshold
            self._recognizer.pause_threshold         = self.cfg.stt_pause_duration
            self._recognizer.dynamic_energy_threshold = True   # auto-adjust
            self._recognizer.dynamic_energy_ratio    = 1.5

            self._microphone = sr.Microphone()

            log.info("Calibrating microphone for ambient noise (2 s)…")
            with self._microphone as source:
                self._recognizer.adjust_for_ambient_noise(source, duration=2)
            self._calibrated = True
            log.info(
                f"Calibration complete — energy threshold: "
                f"{self._recognizer.energy_threshold:.0f}"
            )
        except Exception as exc:
            log.warning(f"STT initialisation failed: {exc}")
        finally:
            self._stt_ready.set()

    def wait_ready(self, timeout: float = 15.0) -> bool:
        """Block until STT subsystem is ready (or timeout)."""
        return self._stt_ready.wait(timeout=timeout)

    # ─────────────────────────────────────────
    #  TTS — PUBLIC API
    # ─────────────────────────────────────────

    def speak(self, text: str, lang: str = "en") -> None:
        """
        Convert text to speech asynchronously.
        Non-blocking — caller does not wait for audio to finish.

        Args:
            text : Text to synthesise.
            lang : Language code ("en" | "ur" | "mixed" | "hi").
        """
        if not text or not text.strip():
            return
        if not self._tts_enabled:
            log.debug(f"[TTS OFF] Suppressing speech: {text[:60]}")
            return

        log.info(f"Speaking [{lang}]: {text[:80]}{'…' if len(text) > 80 else ''}")
        self.bus.publish(Events.AETHER_SPEAKING, {"text": text, "lang": lang})
        self._tts.enqueue(text, lang)

    def speak_blocking(self, text: str, lang: str = "en", timeout: float = 60.0) -> None:
        """
        Speak and block until the TTS queue is empty.
        Useful during startup announcements.
        """
        self.speak(text, lang)
        deadline = time.monotonic() + timeout
        while self._tts.is_speaking() or not self._tts._queue.empty():
            if time.monotonic() > deadline:
                break
            time.sleep(0.1)

    def is_speaking(self) -> bool:
        return self._tts.is_speaking()

    # ─────────────────────────────────────────
    #  STT — SINGLE CAPTURE
    # ─────────────────────────────────────────

    def listen_once(self, timeout: float = 6.0, phrase_limit: float = 12.0) -> Optional[str]:
        """
        Capture a single utterance and return transcribed text.

        Returns:
            Transcribed string, or None on silence / error.
        """
        if not self._stt_ready.is_set():
            log.debug("STT not ready yet — skipping capture.")
            return None

        if not (self._recognizer and self._microphone):
            return self._keyboard_fallback()

        # Don't listen while AETHER is talking or immediately after TTS finishes (echo suppression)
        if self._tts.is_speaking() or (time.monotonic() - self._tts.last_finished_ts) < 0.6:
            time.sleep(0.3)
            return None

        self.bus.publish(Events.LISTENING_START)

        try:
            with self._microphone as source:
                log.debug("Listening…")
                audio = self._recognizer.listen(
                    source,
                    timeout=timeout,
                    phrase_time_limit=phrase_limit,
                )
        except sr.WaitTimeoutError:
            return None
        except Exception as exc:
            log.warning(f"Microphone capture error: {exc}")
            return None
        finally:
            self.bus.publish(Events.LISTENING_STOP)

        return self._transcribe(audio)

    def _transcribe(self, audio: "sr.AudioData") -> Optional[str]:
        """
        Attempt multilingual transcription.
        Strategy: try primary language, then fallback languages on failure.
        """
        primary_lang = self.cfg.stt_language       # e.g. "en-US"
        lang_key     = primary_lang.split("-")[0].lower()
        candidates   = _STT_LANG_MAP.get(lang_key, ["en-US", "ur-PK"])

        # Always try en-US and ur-PK regardless of config so Hinglish is caught
        all_langs = list(dict.fromkeys(candidates + ["en-US", "ur-PK"]))

        for lang_code in all_langs:
            try:
                text = self._recognizer.recognize_google(audio, language=lang_code)
                if text and text.strip():
                    log.info(f"Transcribed [{lang_code}]: {text}")
                    return text.strip()
            except sr.UnknownValueError:
                continue
            except sr.RequestError as exc:
                log.warning(f"Google STT request error ({lang_code}): {exc}")
                break   # No point retrying other languages if network is down
            except Exception as exc:
                log.debug(f"Transcription attempt failed ({lang_code}): {exc}")

        log.debug("Could not transcribe audio.")
        return None

    # ─────────────────────────────────────────
    #  STT — CONTINUOUS LISTENER
    # ─────────────────────────────────────────

    def listen_continuous(
        self,
        callback: Callable[[str], None],
        wake_word_required: bool = False,
    ) -> threading.Thread:
        """
        Start a background thread that continuously listens and calls `callback`
        with each transcribed utterance.

        Args:
            callback            : Called with transcribed text on each utterance.
            wake_word_required  : If True, utterances are only forwarded after the
                                  wake word is detected. Subsequent commands don't
                                  need the wake word until a 15-s silence resets it.
        Returns:
            The background listener thread (daemon).
        """
        thread = threading.Thread(
            target=self._continuous_loop,
            args=(callback, wake_word_required),
            name="AETHER-Listener",
            daemon=True,
        )
        thread.start()
        log.info(f"Continuous listener started (wake_word={'ON' if wake_word_required else 'OFF'}).")
        return thread

    def _continuous_loop(
        self,
        callback: Callable[[str], None],
        wake_word_required: bool,
    ) -> None:
        """Internal loop — runs in background thread."""
        _ACTIVE_WINDOW = 15.0           # seconds after wake-word before reverting
        _SILENCE_RETRIES = 3            # consecutive timeouts before resetting state

        activated       = not wake_word_required
        last_speech_ts  = time.monotonic()
        silent_streak   = 0

        while self._active:
            if self._muted:
                time.sleep(0.5)
                continue

            text = self.listen_once(timeout=5.0, phrase_limit=15.0)

            if not text:
                silent_streak += 1
                # Reset activation after prolonged silence
                if (
                    wake_word_required
                    and activated
                    and silent_streak >= _SILENCE_RETRIES
                    and time.monotonic() - last_speech_ts > _ACTIVE_WINDOW
                ):
                    activated = False
                    log.debug("Wake-word gate reset after silence.")
                continue

            silent_streak  = 0
            last_speech_ts = time.monotonic()

            if wake_word_required and not activated:
                if _contains_wake_word(text):
                    activated = True
                    log.info(f"Wake word detected: '{text}'")
                    # Remove wake word prefix before passing to callback
                    command = _strip_wake_word(text)
                    if command:
                        callback(command)
                    else:
                        self.speak("Yes? I'm listening.", "en")
                else:
                    log.debug(f"No wake word, ignoring: '{text}'")
                continue

            # Already activated or wake word not required
            callback(text)

    # ─────────────────────────────────────────
    #  INTERACTIVE PUSH-TO-TALK
    # ─────────────────────────────────────────

    def listen_for_command(
        self,
        prompt: str = "Listening…",
        timeout: float = 8.0,
    ) -> Optional[str]:
        """
        Announce readiness, capture one utterance, and return it.
        Convenience method for command-driven (non-continuous) mode.
        """
        self.speak(prompt, "en")
        # Wait for TTS to finish before opening mic
        deadline = time.monotonic() + 5.0
        while self._tts.is_speaking() and time.monotonic() < deadline:
            time.sleep(0.05)
        return self.listen_once(timeout=timeout)

    # ─────────────────────────────────────────
    #  KEYBOARD FALLBACK  (if no mic)
    # ─────────────────────────────────────────

    @staticmethod
    def _keyboard_fallback() -> Optional[str]:
        """Read a line from stdin if no microphone is available."""
        try:
            text = input("⌨  Type command (no mic detected): ").strip()
            return text if text else None
        except (EOFError, KeyboardInterrupt):
            return None

    # ─────────────────────────────────────────
    #  CONTROL
    # ─────────────────────────────────────────

    @property
    def has_microphone(self) -> bool:
        """True once STT is calibrated and a microphone is available."""
        return bool(self._recognizer and self._microphone)

    @property
    def is_muted(self) -> bool:
        return self._muted

    @property
    def speech_enabled(self) -> bool:
        return self._tts_enabled

    def set_speech_enabled(self, enabled: bool) -> None:
        """Turn spoken replies on or off (does not affect the microphone)."""
        self._tts_enabled = bool(enabled)
        log.info(f"Spoken replies {'enabled' if enabled else 'disabled'}.")

    def mute(self) -> None:
        """Suspend microphone capture."""
        self._muted = True
        log.info("Voice muted.")

    def unmute(self) -> None:
        """Resume microphone capture."""
        self._muted = False
        log.info("Voice unmuted.")

    def recalibrate(self) -> None:
        """Re-run ambient noise calibration (non-blocking)."""
        self._calibrated = False
        self._stt_ready.clear()
        self._init_thread = threading.Thread(
            target=self._init_stt,
            name="AETHER-STT-Recal",
            daemon=True,
        )
        self._init_thread.start()
        self.speak("Recalibrating microphone. Please stay quiet for two seconds.", "en")

    def select_voice_for_lang(self, lang: str) -> str:
        """Return the edge-tts voice name for a given language code."""
        gender = str(getattr(self.cfg, "tts_voice_gender", "male")).strip().lower()
        profile = _VOICE_MAP.get(lang, _VOICE_MAP["en"])[1 if gender == "female" else 0]
        return profile.value

    def set_voice_gender(self, gender: str) -> str:
        """Switch TTS voice gender between 'male' and 'female' and persist config."""
        g = (gender or "").strip().lower()
        if g not in ("male", "female"):
            raise ValueError("Voice gender must be 'male' or 'female'.")
        self.cfg.tts_voice_gender = g
        self._tts._apply_pyttsx3_gender()
        log.info(f"TTS voice gender set to: {g} (ur-PK={self.select_voice_for_lang('ur')}, en={self.select_voice_for_lang('en')})")
        return g

    def get_voice_gender(self) -> str:
        return str(getattr(self.cfg, "tts_voice_gender", "male")).strip().lower()

    @staticmethod
    def list_microphones() -> list[str]:
        """Return available microphone names when SpeechRecognition/PyAudio is present."""
        if not _STT_AVAILABLE:
            return []
        try:
            return list(sr.Microphone.list_microphone_names())
        except Exception:
            return []

    def shutdown(self) -> None:
        """Cleanly terminate all voice threads."""
        log.info("Voice subsystem shutting down…")
        self._active = False
        self._tts.stop()
        self._tts.join(timeout=3.0)
        log.info("Voice subsystem offline.")


# ─────────────────────────────────────────────
#  SELF-TEST
# ─────────────────────────────────────────────

if __name__ == "__main__":
    from core import AetherKernel

    kernel = AetherKernel()
    voice  = AetherVoice(kernel)

    print("Waiting for STT calibration…")
    voice.wait_ready(timeout=10)

    print(f"STT available : {_STT_AVAILABLE}")
    print(f"edge-tts      : {_EDGE_TTS_AVAILABLE}")
    print(f"pyttsx3       : {_PYTTSX3_AVAILABLE}")
    print(f"pygame        : {_PYGAME_AVAILABLE}")

    # Test TTS
    voice.speak_blocking("AETHER voice subsystem self-test. All systems nominal.", "en")
    voice.speak_blocking("یہ اردو آواز کا امتحان ہے۔", "ur")
    voice.speak_blocking("Theek hai, chalte hain.", "mixed")

    # Test single listen
    print("\n──── Testing STT (speak something) ────")
    result = voice.listen_for_command("I am listening. Please speak now.", timeout=10)
    print(f"You said: {result}")

    voice.shutdown()
    kernel.shutdown()