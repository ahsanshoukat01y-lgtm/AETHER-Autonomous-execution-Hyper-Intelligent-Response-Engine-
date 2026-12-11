"""
AETHER - Autonomous Execution & Hyper-Intelligent Response Engine
security.py — Defensive Cybersecurity Subsystem:
  • RansomwareDetector  (Stage 7): folder activity, rate/rename/entropy heuristics, quarantine & recovery
  • SecurityGuard       (Stage 8): process & session monitoring, security alerts, rules
  • AutoLockManager     (Stage 9): opt-in configurable workstation lock on suspicious activity

Defensive note: Heuristic monitoring provides early warning signals and does NOT
guarantee absolute protection against all threats.
"""

from __future__ import annotations

import ctypes
import json
import math
import os
import platform
import re
import shutil
import tempfile
import threading
import time
import uuid
from collections import Counter, deque
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any, Optional

import psutil

from core import DATA_DIR, AetherKernel, Events, log
from permissions import get_permissions

QUARANTINE_DIR = DATA_DIR / "quarantine"
SECURITY_RULES_FILE = DATA_DIR / "security_rules.json"

SUSPICIOUS_RANSOM_EXTS = {
    ".locked", ".enc", ".encrypted", ".crypt", ".crypto", ".crypted",
    ".ransom", ".locky", ".cerber", ".wannacry", ".zepto", ".odin",
    ".aes256", ".rsa", ".ryk", ".conti", ".lockbit",
}

KNOWN_COMPRESSED_EXTS = {
    ".zip", ".rar", ".7z", ".gz", ".bz2", ".xz", ".tar",
    ".png", ".jpg", ".jpeg", ".gif", ".webp", ".mp3", ".mp4",
    ".mkv", ".avi", ".pdf", ".docx", ".xlsx", ".pptx", ".pyc",
}

SENSITIVITY_PRESETS = {
    "low":    {"mod_rate": 25, "rename_rate": 15, "window_sec": 10.0, "entropy_threshold": 7.6},
    "medium": {"mod_rate": 12, "rename_rate": 8,  "window_sec": 10.0, "entropy_threshold": 7.2},
    "high":   {"mod_rate": 6,  "rename_rate": 4,  "window_sec": 10.0, "entropy_threshold": 6.8},
}


def shannon_entropy(data: bytes) -> float:
    """Compute Shannon entropy (0.0 .. 8.0 bits/byte) of a byte buffer."""
    if not data:
        return 0.0
    counts = Counter(data)
    total = len(data)
    entropy = 0.0
    for count in counts.values():
        p = count / total
        entropy -= p * math.log2(p)
    return entropy


def file_entropy(path: Path, max_bytes: int = 65536) -> float:
    """Safely read up to `max_bytes` from a file and return its Shannon entropy."""
    try:
        with open(path, "rb") as fh:
            chunk = fh.read(max_bytes)
        return shannon_entropy(chunk)
    except OSError:
        return 0.0


@dataclass
class FileActivityEvent:
    timestamp: float
    event_type: str        # "created" | "modified" | "renamed" | "deleted"
    path: str
    old_path: str = ""


@dataclass
class SecurityAlert:
    alert_id: str
    timestamp: str
    category: str          # "ransomware" | "process" | "session" | "autolock"
    severity: str          # "low" | "medium" | "high" | "critical"
    summary: str
    indicators: list[str] = field(default_factory=list)
    affected_paths: list[str] = field(default_factory=list)
    quarantined_paths: list[str] = field(default_factory=list)
    source: str = "real"   # "real" | "simulation"  — simulated alerts never reach Auto-Lock


SIM_MARKER = ".aether_simulation_sandbox"
SIM_NAME_PREFIXES = ("aether_sim", "sim_", "sandbox", "_sim_ransom")
_SIM_OWN_FILES = re.compile(r"^(dummy_doc_\d+\.txt(\.locked)?|_quarantine|" + re.escape(SIM_MARKER) + r")$")


def _real_norm(path: str | Path) -> str:
    return os.path.normcase(os.path.realpath(str(path)))


def validate_simulation_sandbox(path: str | Path, permissions: Any = None) -> Path:
    """
    Accept a folder for the harmless ransomware simulation ONLY if it is safe:
      * strictly inside the system temp folder (or <data>/_sandbox), never the root itself
      * named like a sandbox (aether_sim*, sim_*, sandbox*)
      * not a symlink/junction, not a protected system folder
      * empty, or containing nothing but the simulation's own files
    Raises ValueError otherwise. Nothing is created or modified here.
    """
    p = Path(path).expanduser()
    if p.is_symlink():
        raise ValueError("Simulation sandbox must not be a symlink.")
    rp = Path(os.path.realpath(str(p)))
    roots = [tempfile.gettempdir(), str(DATA_DIR / "_sandbox")]
    rp_n = _real_norm(rp)
    inside = False
    for r in roots:
        r_n = _real_norm(r).rstrip("\\/")
        if rp_n != r_n and rp_n.startswith(r_n + os.sep):
            inside = True
            break
    if not inside:
        raise ValueError(
            f"Simulation sandbox must be a sub-folder of the system temp folder ({tempfile.gettempdir()}); got '{rp}'.")
    if not rp.name.lower().startswith(SIM_NAME_PREFIXES):
        raise ValueError(f"Sandbox folder name must start with one of {SIM_NAME_PREFIXES}; got '{rp.name}'.")
    if permissions is not None and permissions.is_protected_path(rp):
        raise ValueError("Simulation sandbox may not be inside a protected folder.")
    if rp.exists():
        if not rp.is_dir():
            raise ValueError("Simulation sandbox path exists but is not a folder.")
        foreign = [e.name for e in rp.iterdir() if not _SIM_OWN_FILES.match(e.name)]
        if foreign:
            raise ValueError(
                f"Refusing to simulate in '{rp}': it contains files not created by a simulation (e.g. '{foreign[0]}').")
    return rp


class RansomwareDetector:
    """
    Defensive folder monitor for ransomware-like file system patterns:
      1. High file modification / creation rate inside a short window
      2. Mass renaming or appending suspicious encryption extensions
      3. High-entropy file writes on non-archive formats
      4. Process heuristics (high I/O write churn from non-system processes)
    """

    def __init__(
        self,
        kernel: AetherKernel,
        quarantine_dir: Optional[Path] = None,
        allowlist_file: Optional[Path] = None,
        watch_dirs: Optional[list[Path]] = None,
        simulation: bool = False,
    ):
        self.kernel = kernel
        self._simulation = bool(simulation)      # True only for the private detector used by the simulation
        self.cfg = kernel.config
        self.bus = kernel.bus
        self.memory = kernel.memory
        self.quarantine_dir = Path(quarantine_dir) if quarantine_dir else QUARANTINE_DIR
        self.allowlist_file = Path(allowlist_file) if allowlist_file else (DATA_DIR / "ransomware_allowlist.json")
        self.quarantine_dir.mkdir(parents=True, exist_ok=True)

        self._lock = threading.Lock()
        self._events: deque[FileActivityEvent] = deque(maxlen=500)
        self._snapshots: dict[str, dict[str, tuple[float, int]]] = {}
        self._watch_dirs: list[Path] = []
        self._allowlist: set[str] = set()
        self._alerts: list[SecurityAlert] = []
        self._monitoring = False
        self._monitor_thread: Optional[threading.Thread] = None
        self._stop_event = threading.Event()

        self._load_allowlist()
        cfg_dirs = [] if watch_dirs is not None else (getattr(self.cfg, "ransomware_watch_dirs", []) or [])
        for d in cfg_dirs:
            p = Path(d)
            if p.exists() and p.is_dir():
                self._watch_dirs.append(p)

    def _load_allowlist(self) -> None:
        if self.allowlist_file.exists():
            try:
                data = json.loads(self.allowlist_file.read_text(encoding="utf-8"))
                if isinstance(data, list):
                    self._allowlist = {str(Path(p).resolve()).lower() for p in data}
            except Exception as exc:
                log.debug(f"Could not load ransomware allowlist: {exc}")

    def _save_allowlist(self) -> None:
        self.allowlist_file.parent.mkdir(parents=True, exist_ok=True)
        self.allowlist_file.write_text(json.dumps(sorted(self._allowlist), indent=2), encoding="utf-8")

    def mark_false_positive(self, path: str) -> str:
        """Allowlist a path/folder after a false positive so future alerts ignore it."""
        norm = str(Path(path).expanduser().resolve()).lower()
        self._allowlist.add(norm)
        self._save_allowlist()
        self.memory.log_audit("ransomware", "allowlist_add", norm, "ok", "false positive marked safe")
        return f"Marked '{path}' as safe (added to false-positive allowlist)."

    def _is_allowlisted(self, path: str) -> bool:
        try:
            norm = str(Path(path).resolve()).lower()
        except Exception:
            norm = path.lower()
        return any(norm == a or norm.startswith(a + os.sep.lower()) for a in self._allowlist)

    def _thresholds(self) -> dict[str, float]:
        sens = str(getattr(self.cfg, "security_sensitivity", "medium")).lower()
        return SENSITIVITY_PRESETS.get(sens, SENSITIVITY_PRESETS["medium"])

    # ── Watch Folder Management ───────────────

    def add_watch_folder(self, folder: str, persist: bool = True) -> str:
        p = Path(folder).expanduser().resolve()
        if not p.exists() or not p.is_dir():
            raise FileNotFoundError(f"Watch folder does not exist: {folder}")
        with self._lock:
            if p not in self._watch_dirs:
                self._watch_dirs.append(p)
                self._snapshots[str(p)] = self._take_snapshot(p)
            if persist and not self._simulation:
                self.cfg.ransomware_watch_dirs = [str(x) for x in self._watch_dirs]
        self.memory.log_audit("ransomware_sim" if self._simulation else "ransomware",
                              "add_watch_folder", str(p), "ok")
        return f"Added '{p}' to ransomware folder protection."

    def list_watch_folders(self) -> list[str]:
        with self._lock:
            return [str(p) for p in self._watch_dirs]

    @staticmethod
    def _take_snapshot(root: Path, max_files: int = 2000) -> dict[str, tuple[float, int]]:
        snap: dict[str, tuple[float, int]] = {}
        count = 0
        for dirpath, _, filenames in os.walk(str(root), onerror=lambda e: None):
            for fn in filenames:
                fp = Path(dirpath) / fn
                try:
                    st = fp.stat()
                    snap[str(fp)] = (st.st_mtime, st.st_size)
                    count += 1
                    if count >= max_files:
                        return snap
                except OSError:
                    continue
        return snap

    def scan_watched_folders_once(self) -> list[SecurityAlert]:
        """Diff current directory state against snapshots and evaluate activity."""
        now = time.monotonic()
        with self._lock:
            dirs = list(self._watch_dirs)
        for root in dirs:
            new_snap = self._take_snapshot(root)
            with self._lock:
                old_snap = self._snapshots.get(str(root), {})
                self._snapshots[str(root)] = new_snap

            old_keys = set(old_snap)
            new_keys = set(new_snap)
            removed = old_keys - new_keys
            added = new_keys - old_keys
            common = old_keys & new_keys

            # Heuristic pairing of removed + added in same folder -> rename
            if removed and added:
                rem_by_dir: dict[str, list[str]] = {}
                for r in removed:
                    rem_by_dir.setdefault(str(Path(r).parent), []).append(r)
                for a in list(added):
                    parent = str(Path(a).parent)
                    if rem_by_dir.get(parent):
                        old_p = rem_by_dir[parent].pop(0)
                        added.discard(a)
                        removed.discard(old_p)
                        self.record_file_event("renamed", a, old_path=old_p, ts=now)

            for a in added:
                self.record_file_event("created", a, ts=now)
            for r in removed:
                self.record_file_event("deleted", r, ts=now)
            for c in common:
                if new_snap[c] != old_snap[c]:
                    self.record_file_event("modified", c, ts=now)

        alert = self.evaluate_activity()
        return [alert] if alert else []

    def start_monitoring(self, interval: float = 2.0) -> str:
        if self._monitoring:
            return "Ransomware folder monitor is already running."
        self._stop_event.clear()
        self._monitoring = True

        def _loop():
            while not self._stop_event.is_set():
                try:
                    self.scan_watched_folders_once()
                except Exception as exc:
                    log.debug(f"Ransomware monitor poll error: {exc}")
                self._stop_event.wait(interval)

        self._monitor_thread = threading.Thread(target=_loop, name="AETHER-RansomMon", daemon=True)
        self._monitor_thread.start()
        self.memory.log_audit("ransomware", "monitor_start", ",".join(self.list_watch_folders()), "ok")
        return f"Ransomware monitoring started across {len(self._watch_dirs)} folder(s)."

    def stop_monitoring(self) -> str:
        self._stop_event.set()
        self._monitoring = False
        if self._monitor_thread and self._monitor_thread.is_alive():
            self._monitor_thread.join(timeout=2.0)
        self.memory.log_audit("ransomware", "monitor_stop", "", "ok")
        return "Ransomware folder monitoring stopped."

    # ── Event Recording & Detection Engine ────

    def record_file_event(
        self,
        event_type: str,
        path: str,
        old_path: str = "",
        ts: Optional[float] = None,
    ) -> None:
        if self._is_allowlisted(path):
            return
        ev = FileActivityEvent(
            timestamp=ts if ts is not None else time.monotonic(),
            event_type=event_type,
            path=str(path),
            old_path=str(old_path),
        )
        with self._lock:
            self._events.append(ev)

    def evaluate_activity(self, now: Optional[float] = None) -> Optional[SecurityAlert]:
        """Evaluate recent file events + entropy + process I/O heuristics."""
        thresh = self._thresholds()
        t_now = now if now is not None else time.monotonic()
        cutoff = t_now - thresh["window_sec"]

        with self._lock:
            recent = [e for e in self._events if e.timestamp >= cutoff]

        if not recent:
            return None

        mod_events = [e for e in recent if e.event_type in ("modified", "created")]
        ren_events = [e for e in recent if e.event_type == "renamed"]

        indicators: list[str] = []
        affected: list[str] = []
        severity_score = 0

        if len(mod_events) >= thresh["mod_rate"]:
            indicators.append(
                f"High file modification/creation rate: {len(mod_events)} files in {thresh['window_sec']:.0f}s"
            )
            affected.extend(e.path for e in mod_events)
            severity_score += 2

        if len(ren_events) >= thresh["rename_rate"]:
            indicators.append(
                f"Suspicious mass renaming: {len(ren_events)} files renamed in {thresh['window_sec']:.0f}s"
            )
            affected.extend(e.path for e in ren_events)
            severity_score += 2

        # Suspicious extension additions (.locked, .enc, etc.)
        ext_hits = []
        high_entropy_hits = []
        checked_paths = list(dict.fromkeys(e.path for e in recent if e.event_type != "deleted"))
        for p_str in checked_paths[:40]:
            p = Path(p_str)
            suf = p.suffix.lower()
            if suf in SUSPICIOUS_RANSOM_EXTS:
                ext_hits.append(p_str)
            if p.is_file() and suf not in KNOWN_COMPRESSED_EXTS:
                try:
                    if p.stat().st_size >= 64:
                        ent = file_entropy(p)
                        if ent >= thresh["entropy_threshold"]:
                            high_entropy_hits.append((p_str, ent))
                except OSError:
                    pass

        if ext_hits:
            indicators.append(f"Suspicious ransomware-style extensions detected on {len(ext_hits)} file(s)")
            affected.extend(ext_hits)
            severity_score += 2

        if len(high_entropy_hits) >= 3:
            avg_ent = sum(e for _, e in high_entropy_hits) / len(high_entropy_hits)
            indicators.append(
                f"Encryption-like high-entropy writes detected on {len(high_entropy_hits)} file(s) (avg {avg_ent:.2f} bits/byte)"
            )
            affected.extend(p for p, _ in high_entropy_hits)
            severity_score += 2

        if severity_score < 2:
            return None

        # Check safe process heuristics (non-destructive inspection)
        proc_notes = self._inspect_high_io_processes()
        indicators.extend(proc_notes)

        severity = "critical" if severity_score >= 4 else "high" if severity_score >= 3 else "medium"
        unique_affected = list(dict.fromkeys(affected))
        source = "simulation" if self._simulation else "real"
        label = "[SIMULATION] " if self._simulation else ""
        alert = SecurityAlert(
            alert_id=str(uuid.uuid4())[:8],
            timestamp=datetime.now().isoformat(),
            category="ransomware",
            severity=severity,
            summary=f"{label}Potential ransomware-like file activity detected ({len(unique_affected)} affected files).",
            indicators=indicators,
            affected_paths=unique_affected[:50],
            source=source,
        )
        with self._lock:
            self._alerts.append(alert)
        self.memory.log_audit(
            "ransomware_sim" if self._simulation else "ransomware",
            "alert", ",".join(unique_affected[:5]), severity, "; ".join(indicators)
        )
        self.bus.publish(Events.RANSOMWARE_ALERT, {
            "id": alert.alert_id,
            "severity": alert.severity,
            "summary": alert.summary,
            "indicators": alert.indicators,
            "source": source,
        })
        return alert

    @staticmethod
    def _inspect_high_io_processes() -> list[str]:
        """Inspect active processes for unusually heavy disk write counters (safe read-only)."""
        notes: list[str] = []
        try:
            for proc in psutil.process_iter(["pid", "name", "io_counters", "exe"]):
                try:
                    io = proc.info.get("io_counters")
                    if io and getattr(io, "write_bytes", 0) > 250 * 1024 * 1024:
                        exe = proc.info.get("exe") or ""
                        if "temp" in exe.lower() or "appdata\\local\\temp" in exe.lower():
                            notes.append(
                                f"Suspicious high-write process from Temp dir: {proc.info['name']} (PID {proc.info['pid']})"
                            )
                except (psutil.NoSuchProcess, psutil.AccessDenied):
                    continue
        except Exception:
            pass
        return notes[:3]

    # ── Quarantine & Recovery Workflow ────────

    def quarantine_files(self, paths: list[str], reason: str = "suspicious ransomware activity") -> dict[str, Any]:
        """
        Safely isolate flagged files into quarantine/<batch_id>/ with a restore manifest.
        Never deletes user files.
        """
        batch_id = datetime.now().strftime("%Y%m%d_%H%M%S") + "_" + uuid.uuid4().hex[:6]
        batch_dir = self.quarantine_dir / batch_id
        batch_dir.mkdir(parents=True, exist_ok=True)
        manifest: list[dict[str, str]] = []
        moved: list[str] = []

        for raw_p in paths:
            src = Path(raw_p)
            if not src.exists() or not src.is_file():
                continue
            if get_permissions(self.kernel).is_protected_path(src):
                log.warning(f"Quarantine skipped protected path: {src}")
                continue
            dst = batch_dir / f"{len(manifest)}_{src.name}"
            try:
                shutil.move(str(src), str(dst))
                manifest.append({"original": str(src.resolve()), "quarantined": str(dst)})
                moved.append(str(src))
            except Exception as exc:
                log.warning(f"Quarantine move failed for {src}: {exc}")

        meta = {"batch_id": batch_id, "timestamp": datetime.now().isoformat(), "reason": reason, "files": manifest}
        (batch_dir / "manifest.json").write_text(json.dumps(meta, indent=2), encoding="utf-8")
        self.memory.log_audit("ransomware", "quarantine", batch_id, "ok", f"{len(moved)} file(s) isolated")
        return {"batch_id": batch_id, "count": len(moved), "files": moved, "manifest_path": str(batch_dir / "manifest.json")}

    def restore_from_quarantine(self, batch_id: str) -> str:
        """Restore quarantined files (e.g., false positive) back to their original paths."""
        batch_dir = self.quarantine_dir / batch_id
        manifest_path = batch_dir / "manifest.json"
        if not manifest_path.exists():
            raise FileNotFoundError(f"Quarantine batch '{batch_id}' not found.")
        meta = json.loads(manifest_path.read_text(encoding="utf-8"))
        restored = 0
        for item in meta.get("files", []):
            q_path = Path(item["quarantined"])
            orig = Path(item["original"])
            if q_path.exists():
                orig.parent.mkdir(parents=True, exist_ok=True)
                shutil.move(str(q_path), str(orig))
                restored += 1
        self.memory.log_audit("ransomware", "restore_quarantine", batch_id, "ok", f"{restored} file(s) restored")
        return f"Restored {restored} file(s) from quarantine batch '{batch_id}'."

    @staticmethod
    def get_recovery_guidance() -> str:
        return (
            "SAFE RANSOMWARE RECOVERY GUIDANCE\n"
            "---------------------------------\n"
            "1. Disconnect the PC from Wi-Fi/Ethernet immediately to stop network spread.\n"
            "2. Do NOT pay any ransom and do NOT delete encrypted files before making an offline copy.\n"
            "3. Inspect AETHER's security alert log & quarantine manifest to identify when changes started.\n"
            "4. Restore clean files from your verified offline/versioned AETHER backups.\n"
            "5. Run Windows Defender Offline Scan and review Startup Apps before reconnecting."
        )

    @staticmethod
    def _path_under(path: str, root: Path) -> bool:
        """True if `path` is `root` or inside it (used only to scope simulation cleanup)."""
        if not path:
            return False
        try:
            p = Path(path).resolve()
            r = Path(root).resolve()
        except Exception:
            return False
        return p == r or r in p.parents

    def _purge_simulation_state(self, sim_root: Path) -> None:
        """
        Remove every trace of a harmless simulation from the LIVE detector:
        buffered file events, in-memory alerts and the folder snapshot that
        belong to the simulation sandbox. Events/alerts from anywhere else
        (i.e. real activity) are left untouched, and no detection threshold
        or allowlist rule is changed.
        """
        with self._lock:
            kept = [
                e for e in self._events
                if not (self._path_under(e.path, sim_root) or self._path_under(e.old_path, sim_root))
            ]
            self._events.clear()
            self._events.extend(kept)
            self._alerts = [
                a for a in self._alerts
                if not any(self._path_under(ap, sim_root) for ap in a.affected_paths)
            ]
            for key in [k for k in self._snapshots if self._path_under(k, sim_root)]:
                self._snapshots.pop(key, None)

    def run_harmless_simulation(self, sandbox_dir: Optional[Path] = None) -> dict[str, Any]:
        """
        100% harmless detection test, isolated from the live detector:
          * runs inside a validated sandbox (system temp folder only; see validate_simulation_sandbox)
          * uses a PRIVATE detector instance, so the real event buffer, alerts, watch folders,
            allowlist, quarantine folder and configuration are never touched
          * its alerts are labelled SIMULATION and can never trigger Auto-Lock
          * cleanup removes only the files this simulation created
        """
        perms = get_permissions(self.kernel)
        created_dir = False
        if sandbox_dir is None:
            sim_root = Path(tempfile.mkdtemp(prefix="aether_sim_"))
            created_dir = True
        else:
            sim_root = validate_simulation_sandbox(sandbox_dir, perms)
            if not sim_root.exists():
                sim_root.mkdir(parents=True)
                created_dir = True
        sim_root = validate_simulation_sandbox(sim_root, perms)        # re-check the final path

        marker = sim_root / SIM_MARKER
        marker.write_text("AETHER harmless simulation sandbox. Safe to delete.\n", encoding="utf-8")
        sim = RansomwareDetector(
            self.kernel,
            quarantine_dir=sim_root / "_quarantine",
            allowlist_file=sim_root / "_no_allowlist.json",
            watch_dirs=[],
            simulation=True,
        )
        own_files: list[Path] = []
        self.memory.log_audit("ransomware_sim", "simulation_start", str(sim_root), "ok", "sandbox validated")

        def _own(fp: Path) -> Path:
            """Every file operation is checked: it must be inside the sandbox."""
            if not RansomwareDetector._path_under(str(fp), sim_root):
                raise RuntimeError(f"Simulation refused to touch a path outside its sandbox: {fp}")
            return fp

        try:
            sim.add_watch_folder(str(sim_root), persist=False)
            created_files: list[Path] = []
            for i in range(10):
                fp = _own(sim_root / f"dummy_doc_{i}.txt")
                fp.write_text(f"Harmless AETHER test file #{i}\n" * 10, encoding="utf-8")
                created_files.append(fp)
                own_files.append(fp)

            sim.scan_watched_folders_once()

            renamed_files: list[str] = []
            for fp in created_files:
                _own(fp).write_bytes(os.urandom(256))
                new_fp = _own(fp.with_name(fp.name + ".locked"))
                fp.rename(new_fp)
                own_files.append(new_fp)
                renamed_files.append(str(new_fp))

            alerts = sim.scan_watched_folders_once()
            if not alerts:
                for r in renamed_files:
                    sim.record_file_event("renamed", r, old_path=r.removesuffix(".locked"))
                alert = sim.evaluate_activity()
                if alert:
                    alerts = [alert]

            q_result = sim.quarantine_files(renamed_files[:3], reason="harmless simulation test")
            restored_msg = sim.restore_from_quarantine(q_result["batch_id"])

            return {
                "simulation": True,
                "label": "SIMULATION",
                "sandbox": str(sim_root),
                "detected": bool(alerts),
                "alert_count": len(alerts),
                "severity": alerts[0].severity if alerts else "none",
                "indicators": alerts[0].indicators if alerts else [],
                "quarantined_test_files": q_result["count"],
                "restored": restored_msg,
                "guidance": self.get_recovery_guidance(),
            }
        finally:
            # Remove ONLY what the simulation created, then the sandbox itself if it is now empty.
            for fp in own_files:
                try:
                    if fp.exists() and _SIM_OWN_FILES.match(fp.name):
                        fp.unlink()
                except OSError:
                    pass
            shutil.rmtree(sim_root / "_quarantine", ignore_errors=True)
            try:
                marker.unlink()
            except OSError:
                pass
            if created_dir:
                try:
                    sim_root.rmdir()                     # rmdir, never rmtree: refuses if anything unexpected is inside
                except OSError:
                    pass
            self._purge_simulation_state(sim_root)       # defence in depth for the live detector
            try:
                self.memory.log_audit("ransomware_sim", "simulation_complete", str(sim_root), "ok",
                                      "sandbox cleaned; live detector untouched")
            except Exception:
                pass

    @staticmethod
    def format_simulation_report(res: dict[str, Any]) -> str:
        """Human-readable, clearly-labelled report for a simulation result."""
        lines = [
            "[SIMULATION] Harmless ransomware-detection test",
            "-----------------------------------------------",
            "This was a TEST in a temporary sandbox. No real files were touched,",
            "no real alert was raised and Auto-Lock was not triggered.",
            f"Sandbox       : {res.get('sandbox', '?')} (cleaned up)",
            f"Detected      : {'YES' if res.get('detected') else 'NO'} (severity: {res.get('severity', 'none')})",
        ]
        for ind in res.get("indicators", [])[:5]:
            lines.append(f"  • {ind}")
        lines.append(f"Quarantine    : {res.get('quarantined_test_files', 0)} test file(s) isolated, then {res.get('restored', '')}")
        return "\n".join(lines)

    def status_report(self) -> str:
        thresh = self._thresholds()
        lines = [
            "AETHER RANSOMWARE DETECTOR STATUS",
            "---------------------------------",
            f"Monitoring Active : {'Yes' if self._monitoring else 'Standby (on-demand scan ready)'}",
            f"Sensitivity       : {getattr(self.cfg, 'security_sensitivity', 'medium')}",
            f"Thresholds        : {int(thresh['mod_rate'])} mods / {int(thresh['rename_rate'])} renames per {thresh['window_sec']:.0f}s | entropy >= {thresh['entropy_threshold']}",
            f"Watched Folders   : {len(self._watch_dirs)}",
            f"Alerts Recorded   : {len(self._alerts)} (real alerts only; simulations are tracked separately)",
            "Note: Heuristic detection aids early warning and does not guarantee absolute protection.",
        ]
        if self._watch_dirs:
            lines.extend(f"  • {d}" for d in self._watch_dirs)
        return "\n".join(lines)


class SecurityGuard:
    """
    Stage 8: Defensive Security Monitor (process anomalies, active sessions, rules & history).
    """

    def __init__(self, kernel: AetherKernel, ransomware: Optional[RansomwareDetector] = None):
        self.kernel = kernel
        self.cfg = kernel.config
        self.bus = kernel.bus
        self.memory = kernel.memory
        self.ransomware = ransomware or RansomwareDetector(kernel)
        self.rules = {
            "monitor_temp_executables": True,
            "monitor_high_cpu_unknown": True,
            "monitor_sessions": True,
            "high_cpu_threshold": 90.0,
        }
        self._load_rules()

    def _load_rules(self) -> None:
        if SECURITY_RULES_FILE.exists():
            try:
                data = json.loads(SECURITY_RULES_FILE.read_text(encoding="utf-8"))
                if isinstance(data, dict):
                    self.rules.update(data)
            except Exception:
                pass

    def save_rules(self) -> None:
        SECURITY_RULES_FILE.parent.mkdir(parents=True, exist_ok=True)
        SECURITY_RULES_FILE.write_text(json.dumps(self.rules, indent=2), encoding="utf-8")

    def set_sensitivity(self, level: str) -> str:
        lvl = (level or "").strip().lower()
        if lvl not in SENSITIVITY_PRESETS:
            raise ValueError("Sensitivity must be 'low', 'medium', or 'high'.")
        self.cfg.security_sensitivity = lvl
        self.cfg.save()
        self.memory.log_audit("security", "set_sensitivity", lvl, "ok")
        return f"Security monitoring sensitivity set to '{lvl}'."

    def check_processes(self) -> list[dict[str, Any]]:
        """Inspect running processes for defensive heuristic anomalies."""
        findings: list[dict[str, Any]] = []
        temp_markers = ("\\temp\\", "/tmp/", "\\appdata\\local\\temp\\")
        for proc in psutil.process_iter(["pid", "name", "exe", "cpu_percent", "username"]):
            try:
                exe = (proc.info.get("exe") or "")
                exe_low = exe.lower()
                name = proc.info.get("name") or "unknown"
                if self.rules.get("monitor_temp_executables") and any(m in exe_low for m in temp_markers):
                    findings.append({
                        "pid": proc.info["pid"],
                        "name": name,
                        "reason": f"Executable running from temporary directory: {exe}",
                        "severity": "medium",
                    })
                cpu = proc.info.get("cpu_percent") or 0.0
                if self.rules.get("monitor_high_cpu_unknown") and cpu >= float(self.rules.get("high_cpu_threshold", 90.0)):
                    findings.append({
                        "pid": proc.info["pid"],
                        "name": name,
                        "reason": f"Sustained high CPU ({cpu:.1f}%)",
                        "severity": "low",
                    })
            except (psutil.NoSuchProcess, psutil.AccessDenied):
                continue
        return findings[:20]

    def check_sessions(self) -> list[dict[str, str]]:
        """List active user/login sessions via psutil."""
        sessions: list[dict[str, str]] = []
        try:
            for u in psutil.users():
                started = datetime.fromtimestamp(u.started).strftime("%Y-%m-%d %H:%M:%S")
                sessions.append({
                    "user": u.name,
                    "terminal": str(u.terminal or "console"),
                    "host": str(u.host or "local"),
                    "started": started,
                })
        except Exception as exc:
            log.debug(f"Session check error: {exc}")
        return sessions

    def run_security_scan(self) -> str:
        proc_findings = self.check_processes()
        sessions = self.check_sessions()
        rw_alerts = self.ransomware.scan_watched_folders_once()

        self.memory.log_audit(
            "security", "scan", "system", "ok",
            f"proc_findings={len(proc_findings)}, sessions={len(sessions)}, rw_alerts={len(rw_alerts)}"
        )

        lines = [
            "AETHER SECURITY GUARD SCAN REPORT",
            "---------------------------------",
            f"Sensitivity        : {getattr(self.cfg, 'security_sensitivity', 'medium')}",
            f"Active Sessions    : {len(sessions)}",
        ]
        for s in sessions[:5]:
            lines.append(f"  • User: {s['user']} | Host: {s['host']} | Started: {s['started']}")

        lines.append(f"Process Anomalies  : {len(proc_findings)}")
        for f in proc_findings[:6]:
            lines.append(f"  • [{f['severity'].upper()}] {f['name']} (PID {f['pid']}) — {f['reason']}")

        lines.append(f"Ransomware Alerts  : {len(rw_alerts)}")
        for a in rw_alerts:
            lines.append(f"  • [{a.severity.upper()}] {a.summary}")

        if not proc_findings and not rw_alerts:
            lines.append("Status: No suspicious indicators detected in this scan.")
        lines.append("Disclaimer: Defensive heuristics assist monitoring and do not guarantee absolute protection.")
        return "\n".join(lines)

    def security_history(self, limit: int = 20) -> str:
        rows = self.memory.get_audit_logs(limit=limit)
        sec = [r for r in rows if r["category"] in ("security", "ransomware", "autolock", "ransomware_sim")]
        if not sec:
            return "No security events recorded yet."
        lines = [f"SECURITY EVENT HISTORY ({len(sec)} entries):", "--------------------------------------"]
        for r in sec:
            ts = r["timestamp"][:19].replace("T", " ")
            cat = "[SIMULATION]" if r["category"] == "ransomware_sim" else r["category"].upper()
            lines.append(f"  [{ts}] {cat} {r['action']} ({r['status']}) — {r['target']} {r['details']}".strip())
        return "\n".join(lines)


SEVERITY_ORDER = {"low": 0, "medium": 1, "high": 2, "critical": 3}
AUTOLOCK_KILL_SWITCH = DATA_DIR / "AUTOLOCK_DISABLED"


class AutoLockManager:
    """
    Unauthorized-activity Auto-Lock (Stage 9, hardened in Stage 2).

    OFF by default; the user must enable it. Even when enabled, a lock only happens if ALL hold:
      1. the alert is REAL (simulations never lock)
      2. severity >= the user's threshold (autolock_min_severity, else derived from sensitivity)
      3. the permissions policy for 'auto_lock' is not 'deny'
      4. corroboration: `autolock_confirmations` distinct alerts within the confirm window
         (so one harmless false positive can never lock the PC)
      5. a grace period (autolock_grace_seconds) passes without the user saying 'cancel lock'
      6. the cooldown since the previous automatic lock has elapsed
      7. the emergency kill-switch file <data>/AUTOLOCK_DISABLED does not exist
    Locking only calls Windows LockWorkStation: the user unlocks with their normal password;
    nothing is shut down, closed or deleted. Shutdown of AETHER cancels any pending lock.
    """

    confirm_window_seconds = 120.0

    def __init__(
        self,
        kernel: AetherKernel,
        lock_fn: Optional[Any] = None,
        subscribe: bool = True,
        permissions: Any = None,
    ):
        self.kernel = kernel
        self.cfg = kernel.config
        self.bus = kernel.bus
        self.memory = kernel.memory
        self.permissions = permissions or get_permissions(kernel)
        self._lock_fn = lock_fn or self._windows_lock
        self.last_lock_ts: float = 0.0                      # time.monotonic() of the last lock; 0 = never
        self.rules = {
            "lock_on_ransomware_critical": True,
            "lock_on_unauthorized_session": True,
        }
        self._mx = threading.Lock()
        self._recent: list[tuple[float, str]] = []          # (monotonic ts, alert key) for corroboration
        self._pending_timer: Optional[threading.Timer] = None
        self._pending_reason = ""
        if subscribe:
            self.bus.subscribe(Events.RANSOMWARE_ALERT, self._on_ransomware_alert)

    # ── settings (read live from config so changes apply immediately) ──

    @property
    def enabled(self) -> bool:
        return bool(getattr(self.cfg, "security_auto_lock_enabled", False))

    @property
    def cooldown_seconds(self) -> float:
        return max(0.0, float(getattr(self.cfg, "autolock_cooldown_seconds", 300.0)))

    @cooldown_seconds.setter
    def cooldown_seconds(self, value: float) -> None:
        self.cfg.autolock_cooldown_seconds = max(0.0, float(value))

    @property
    def grace_seconds(self) -> float:
        return min(300.0, max(0.0, float(getattr(self.cfg, "autolock_grace_seconds", 20.0))))

    @property
    def confirmations(self) -> int:
        return min(10, max(1, int(getattr(self.cfg, "autolock_confirmations", 2))))

    @property
    def min_severity(self) -> str:
        explicit = str(getattr(self.cfg, "autolock_min_severity", "") or "").lower()
        if explicit in SEVERITY_ORDER:
            return explicit
        sens = str(getattr(self.cfg, "security_sensitivity", "medium")).lower()
        return {"low": "critical", "medium": "high", "high": "medium"}.get(sens, "high")

    @staticmethod
    def kill_switch_active() -> bool:
        return AUTOLOCK_KILL_SWITCH.exists()

    # ── helpers ──

    def _audit(self, action: str, target: str, status: str, details: str = "") -> None:
        try:
            if not self.memory.is_closed:
                self.memory.log_audit("autolock", action, target, status, details)
        except Exception:
            pass                                             # never let auditing break a safety path

    @staticmethod
    def _windows_lock() -> bool:
        if platform.system() == "Windows":
            ctypes.windll.user32.LockWorkStation()
            return True
        return False

    def _severity_ok(self, severity: str) -> bool:
        return SEVERITY_ORDER.get(severity.lower(), -1) >= SEVERITY_ORDER[self.min_severity]

    # ── user controls ──

    def enable(self) -> str:
        self.cfg.security_auto_lock_enabled = True
        self.cfg.save()
        self._audit("enable", "workstation", "ok")
        note = " (WARNING: the kill-switch file exists, so locking stays blocked until it is removed)" if self.kill_switch_active() else ""
        return (f"Auto-Lock armed (user-enabled){note}. It locks only for REAL alerts of '{self.min_severity}' severity or worse, "
                f"after {self.confirmations} corroborating alert(s) and a {self.grace_seconds:.0f}s warning you can cancel "
                f"by saying 'cancel lock'. Unlock with your normal Windows password.")

    def disable(self) -> str:
        self.cfg.security_auto_lock_enabled = False
        self.cfg.save()
        self.cancel_pending(quiet=True)
        with self._mx:
            self._recent.clear()
        self._audit("disable", "workstation", "ok")
        return "Auto-Lock disarmed. Any pending lock was cancelled."

    def configure(
        self,
        min_severity: Optional[str] = None,
        grace_seconds: Optional[float] = None,
        confirmations: Optional[int] = None,
        cooldown_seconds: Optional[float] = None,
    ) -> str:
        """Change thresholds. Values are validated; nothing is changed if any value is invalid."""
        changes: list[str] = []
        if min_severity is not None:
            sev = str(min_severity).strip().lower()
            if sev not in ("medium", "high", "critical"):
                raise ValueError("Minimum severity must be 'medium', 'high' or 'critical'.")
        if grace_seconds is not None and not (0 <= float(grace_seconds) <= 300):
            raise ValueError("Grace period must be between 0 and 300 seconds.")
        if confirmations is not None and not (1 <= int(confirmations) <= 10):
            raise ValueError("Confirmations must be between 1 and 10.")
        if cooldown_seconds is not None and not (0 <= float(cooldown_seconds) <= 86400):
            raise ValueError("Cooldown must be between 0 and 86400 seconds.")
        if min_severity is not None:
            self.cfg.autolock_min_severity = sev
            changes.append(f"minimum severity={sev}")
        if grace_seconds is not None:
            self.cfg.autolock_grace_seconds = float(grace_seconds)
            changes.append(f"grace={float(grace_seconds):g}s")
        if confirmations is not None:
            self.cfg.autolock_confirmations = int(confirmations)
            changes.append(f"confirmations={int(confirmations)}")
        if cooldown_seconds is not None:
            self.cfg.autolock_cooldown_seconds = float(cooldown_seconds)
            changes.append(f"cooldown={float(cooldown_seconds):g}s")
        if not changes:
            return "No Auto-Lock settings were changed. " + self.status()
        self.cfg.save()
        self._audit("configure", "settings", "ok", ", ".join(changes))
        return "Auto-Lock settings updated: " + ", ".join(changes) + "."

    def cancel_pending(self, quiet: bool = False) -> str:
        """Abort a lock that is in its grace period. Always works, never needs confirmation."""
        with self._mx:
            timer, self._pending_timer = self._pending_timer, None
            reason, self._pending_reason = self._pending_reason, ""
        if timer is None:
            return "No automatic lock is pending."
        timer.cancel()
        if not quiet:
            self._audit("cancel_pending", reason, "ok", "cancelled by user")
        return "Pending automatic lock cancelled. Nothing was locked."

    def shutdown(self) -> None:
        """Called when AETHER exits: a pending lock must never fire after the app is gone."""
        self.cancel_pending(quiet=True)

    # ── event hook ──

    def _on_ransomware_alert(self, data: Any) -> None:
        """Bus handler. Only REAL alerts are evaluated; simulations are ignored entirely."""
        if not isinstance(data, dict):
            return
        if data.get("source", "real") != "real":
            return
        try:
            self.evaluate_and_lock(
                str(data.get("summary", "ransomware alert")),
                severity=str(data.get("severity", "high")),
                source="real",
                alert_id=str(data.get("id", "")) or None,
            )
        except Exception as exc:
            log.warning(f"Auto-Lock evaluation failed safely (no lock performed): {exc}")

    # ── decision engine ──

    def evaluate_and_lock(
        self,
        reason: str,
        severity: str = "high",
        dry_run: bool = False,
        source: str = "real",
        alert_id: Optional[str] = None,
    ) -> dict[str, Any]:
        """
        Decide whether to lock. dry_run never locks and never starts a timer: it reports the decision.
        Returns a dict: locked / pending / pending_confirmation / would_lock / dry_run / reason.
        """
        if source != "real":
            self._audit("skipped_simulation", reason, "skipped")
            return {"locked": False, "simulation": True,
                    "reason": "Simulated alert: Auto-Lock never fires for simulations."}
        if not self.enabled and not dry_run:
            self._audit("skipped_disabled", reason, "skipped")
            return {"locked": False, "reason": "Auto-Lock is disabled by user setting."}
        if not dry_run and self.kill_switch_active():
            self._audit("skipped_kill_switch", reason, "skipped")
            return {"locked": False, "reason": f"Emergency kill-switch file present ({AUTOLOCK_KILL_SWITCH.name}); Auto-Lock blocked."}
        if not self._severity_ok(severity):
            return {"locked": False,
                    "reason": f"Severity '{severity}' is below the Auto-Lock threshold ('{self.min_severity}')."}
        decision = self.permissions.check("auto_lock", reason)
        if not decision.allowed:
            self._audit("skipped_policy", reason, "denied")
            return {"locked": False, "reason": decision.reason}

        if dry_run:
            self.bus.publish(Events.SECURITY_ALERT, f"[DRY-RUN] Auto-Lock would trigger: {reason}")
            self._audit("dry_run_trigger", reason, "ok", f"severity={severity}")
            return {"locked": False, "dry_run": True, "would_lock": True, "reason": reason,
                    "needs_confirmations": self.confirmations, "grace_seconds": self.grace_seconds}

        now = time.monotonic()
        if self.last_lock_ts > 0 and (now - self.last_lock_ts) < self.cooldown_seconds:
            return {"locked": False, "reason": "Auto-Lock cooldown active."}

        with self._mx:
            if self._pending_timer is not None:
                return {"locked": False, "pending": True,
                        "reason": "A lock is already pending; say 'cancel lock' to stop it."}
            self._recent = [(t, k) for t, k in self._recent if now - t <= self.confirm_window_seconds]
            key = alert_id or reason
            if key not in {k for _, k in self._recent}:
                self._recent.append((now, key))
            count = len({k for _, k in self._recent})
            if count < self.confirmations:
                self._audit("awaiting_corroboration", reason, "pending", f"{count}/{self.confirmations}")
                return {"locked": False, "pending_confirmation": True,
                        "reason": f"Awaiting corroboration ({count}/{self.confirmations} qualifying alerts "
                                  f"within {self.confirm_window_seconds:.0f}s); not locking yet."}
            self._recent.clear()
            grace = self.grace_seconds
            if grace > 0:
                timer = threading.Timer(grace, self._fire_after_grace, args=(reason,))
                timer.daemon = True
                self._pending_timer, self._pending_reason = timer, reason
                timer.start()
        if grace > 0:
            self.bus.publish(Events.SECURITY_ALERT,
                             f"Auto-Lock will lock this PC in {grace:.0f}s because: {reason}. Say 'cancel lock' to stop it.")
            self._audit("grace_started", reason, "pending", f"{grace:g}s")
            return {"locked": False, "pending": True, "grace_seconds": grace, "reason": reason}
        return self._do_lock(reason)

    def _fire_after_grace(self, reason: str) -> None:
        with self._mx:
            if self._pending_timer is None:                  # cancelled in the meantime
                return
            self._pending_timer = None
            self._pending_reason = ""
        if not self.enabled or self.kill_switch_active() or self.memory.is_closed:
            self._audit("grace_aborted", reason, "skipped", "disabled / kill-switch / shutting down")
            return
        self._do_lock(reason)

    def _do_lock(self, reason: str) -> dict[str, Any]:
        try:
            ok = bool(self._lock_fn())
        except Exception as exc:
            self._audit("trigger", reason, "failed", str(exc)[:120])
            return {"locked": False, "reason": f"Lock failed safely: {exc}"}
        if ok:
            self.last_lock_ts = time.monotonic()
            self._audit("trigger", reason, "ok")
            return {"locked": True, "reason": reason}
        return {"locked": False, "reason": "Workstation lock API only available on Windows."}

    def status(self) -> str:
        pending = " | LOCK PENDING (say 'cancel lock')" if self._pending_timer is not None else ""
        kill = " | KILL-SWITCH ACTIVE" if self.kill_switch_active() else ""
        return (
            f"Auto-Lock: {'ARMED' if self.enabled else 'DISABLED (safe default)'} | "
            f"Sensitivity: {getattr(self.cfg, 'security_sensitivity', 'medium')} | "
            f"Min severity: {self.min_severity} | Corroboration: {self.confirmations} alert(s) | "
            f"Grace: {self.grace_seconds:g}s | Cooldown: {self.cooldown_seconds:g}s{pending}{kill}"
        )
