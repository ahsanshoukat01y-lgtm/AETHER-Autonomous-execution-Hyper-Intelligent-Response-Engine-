"""
AETHER - Autonomous Execution & Hyper-Intelligent Response Engine
permissions.py — Permissions Manager: protected paths, protected processes,
                 action policies, confirmation rules, and audit trail.
"""

from __future__ import annotations

import json
import ntpath
import os
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Optional

from core import DATA_DIR, AetherKernel, log

PERMISSIONS_FILE = DATA_DIR / "permissions.json"

DEFAULT_PROTECTED_PROCESSES = {
    "system", "system idle process", "csrss", "wininit", "winlogon",
    "services", "lsass", "smss", "svchost", "dwm", "explorer",
    "registry", "memory compression", "init", "systemd", "kernel_task", "launchd",
}

DEFAULT_PROTECTED_DIRS = [
    r"C:\Windows",
    r"C:\Program Files",
    r"C:\Program Files (x86)",
    r"C:\ProgramData",
    "/System",
    "/usr",
    "/bin",
    "/sbin",
    "/etc",
]

# Policy values: "allow" | "confirm" | "deny"
DEFAULT_POLICIES: dict[str, str] = {
    "file_read":        "allow",
    "file_create":      "allow",
    "file_copy":        "allow",
    "file_move":        "confirm",
    "file_rename":      "confirm",
    "file_delete":      "confirm",
    "folder_organize":  "confirm",
    "process_kill":     "confirm",
    "system_shutdown":  "confirm",
    "system_restart":   "confirm",
    "backup_restore":   "confirm",
    "storage_cleanup":  "confirm",
    "code_modify":      "confirm",
    "auto_lock":        "confirm",
}


# A path "looks Windows" if it starts with a drive letter (C:\\ or C:/) or is a UNC path.
_WIN_PATH_RE = re.compile(r"^(?:[A-Za-z]:(?:[\\/]|$)|\\\\|//)")


def _looks_windows(path: str) -> bool:
    return bool(_WIN_PATH_RE.match(str(path).strip()))


def _canonical_key(path: str | Path) -> tuple[str, str]:
    """
    Return (flavor, normalised-string) used ONLY for protected-path comparison.

    Windows-style paths are compared with Windows rules (case-insensitive,
    both slash types, '..' collapsed) on ANY host, so protection of
    C:\\Windows works identically on Windows 11 and in a Linux test run.
    On a real Windows host the path is also resolved (symlinks, junctions,
    8.3 short names) when possible.
    """
    raw = str(path).strip()
    if raw.startswith("\\\\?\\"):                 # \\?\C:\... extended-length prefix
        raw = raw[4:]
    if _looks_windows(raw):
        if os.name == "nt":
            try:
                raw = os.path.realpath(raw)
            except Exception:
                pass
        norm = ntpath.normcase(ntpath.normpath(raw)).rstrip("\\")
        if len(norm) == 2 and norm[1] == ":":          # bare drive "c:" -> "c:\\"
            norm += "\\"
        return ("win", norm)
    try:
        resolved = str(Path(raw).expanduser().resolve())
    except Exception:
        resolved = os.path.abspath(raw)
    return ("posix", resolved.lower().rstrip("\\/") if os.name == "nt" else resolved.rstrip("/"))


def _is_inside(target: tuple[str, str], parent: tuple[str, str]) -> bool:
    if target[0] != parent[0] or not parent[1]:
        return False
    sep = "\\" if target[0] == "win" else "/"
    t, p = target[1], parent[1].rstrip(sep) or parent[1]
    return t == p or t.startswith(p.rstrip(sep) + sep)


def _live_windows_system_dirs() -> list[str]:
    """Real Windows system folders from environment variables (if running on Windows)."""
    found: list[str] = []
    for var in ("SystemRoot", "windir", "ProgramFiles", "ProgramFiles(x86)", "ProgramData"):
        val = os.environ.get(var)
        if val and _looks_windows(val):
            found.append(val)
    return found


@dataclass
class PermissionDecision:
    allowed: bool
    requires_confirmation: bool
    reason: str
    policy: str


class PermissionsManager:
    """
    Central permission validator and audit-trail recorder for AETHER.
    Enforces protected directories, protected system processes, and
    user-configurable per-action policies.
    """

    def __init__(self, kernel: AetherKernel, policy_file: Optional[Path] = None):
        self.kernel = kernel
        self.memory = kernel.memory
        self.policy_file = Path(policy_file) if policy_file else PERMISSIONS_FILE
        self.policies: dict[str, str] = dict(DEFAULT_POLICIES)
        self.protected_dirs: list[str] = []
        self.protected_processes: set[str] = set(DEFAULT_PROTECTED_PROCESSES)
        self._mtime: float = -1.0
        self._load()

    def _file_mtime(self) -> float:
        try:
            return self.policy_file.stat().st_mtime_ns
        except OSError:
            return -1.0

    def reload(self) -> None:
        """Discard in-memory state and re-read the policy file (defaults + user file)."""
        self.policies = dict(DEFAULT_POLICIES)
        self.protected_processes = set(DEFAULT_PROTECTED_PROCESSES)
        self._load()

    def refresh_if_changed(self) -> None:
        """Pick up policy edits made through ANOTHER manager instance or by hand."""
        if self._file_mtime() != self._mtime:
            self.reload()

    def _load(self) -> None:
        self._mtime = self._file_mtime()
        default_dirs = [d for d in DEFAULT_PROTECTED_DIRS if Path(d).exists() or d.startswith("C:\\")]
        default_dirs += _live_windows_system_dirs()      # e.g. Windows installed on D:
        self.protected_dirs = list(dict.fromkeys(default_dirs))
        if self.policy_file.exists():
            try:
                raw = json.loads(self.policy_file.read_text(encoding="utf-8"))
                if isinstance(raw.get("policies"), dict):
                    for k, v in raw["policies"].items():
                        if v in ("allow", "confirm", "deny"):
                            self.policies[k] = v
                if isinstance(raw.get("protected_dirs"), list):
                    for d in raw["protected_dirs"]:
                        if d and d not in self.protected_dirs:
                            self.protected_dirs.append(str(d))
                if isinstance(raw.get("protected_processes"), list):
                    for p in raw["protected_processes"]:
                        if p:
                            self.protected_processes.add(str(p).lower().removesuffix(".exe"))
            except Exception as exc:
                log.warning(f"Permissions load warning: {exc}")

    def save(self) -> None:
        self.policy_file.parent.mkdir(parents=True, exist_ok=True)
        payload = {
            "policies": self.policies,
            "protected_dirs": self.protected_dirs,
            "protected_processes": sorted(self.protected_processes),
        }
        self.policy_file.write_text(json.dumps(payload, indent=2), encoding="utf-8")
        self._mtime = self._file_mtime()

    # ── Path & Process Protection ─────────────

    @staticmethod
    def _norm_path(path: str | Path) -> Path:
        try:
            return Path(path).expanduser().resolve()
        except Exception:
            return Path(os.path.abspath(str(path)))

    def is_protected_path(self, path: str | Path) -> bool:
        """Return True if path is inside (or equal to) a protected directory."""
        if not path:
            return False
        self.refresh_if_changed()
        target = _canonical_key(path)
        for pdir in self.protected_dirs:
            if _is_inside(target, _canonical_key(pdir)):
                return True
        return False

    def is_protected_process(self, name: str) -> bool:
        self.refresh_if_changed()
        base = (name or "").strip().lower().removesuffix(".exe")
        return base in self.protected_processes

    def add_protected_directory(self, path: str) -> str:
        norm = str(self._norm_path(path))
        if norm not in self.protected_dirs:
            self.protected_dirs.append(norm)
            self.save()
            self.memory.log_audit("permissions", "add_protected_dir", norm, "ok")
            return f"Protected directory added: {norm}"
        return f"Directory is already protected: {norm}"

    def remove_protected_directory(self, path: str) -> str:
        norm = str(self._norm_path(path)).lower()
        before = len(self.protected_dirs)
        self.protected_dirs = [d for d in self.protected_dirs if str(self._norm_path(d)).lower() != norm]
        if len(self.protected_dirs) < before:
            self.save()
            self.memory.log_audit("permissions", "remove_protected_dir", norm, "ok")
            return f"Removed '{path}' from protected directories."
        return f"Directory '{path}' was not in protected directories."

    def add_protected_process(self, name: str) -> str:
        base = (name or "").strip().lower().removesuffix(".exe")
        if not base:
            raise ValueError("Process name cannot be empty.")
        self.protected_processes.add(base)
        self.save()
        self.memory.log_audit("permissions", "add_protected_process", base, "ok")
        return f"Process '{base}' added to protected list."

    def set_policy(self, action: str, policy: str) -> str:
        act = (action or "").strip().lower()
        pol = (policy or "").strip().lower()
        if pol not in ("allow", "confirm", "deny"):
            raise ValueError("Policy must be 'allow', 'confirm', or 'deny'.")
        self.policies[act] = pol
        self.save()
        self.memory.log_audit("permissions", "set_policy", f"{act}={pol}", "ok")
        return f"Permission policy updated: {act} -> {pol}."

    # ── Validation Gate ───────────────────────

    def check(self, action: str, target: str = "", destructive: bool = False) -> PermissionDecision:
        """
        Validate whether an action on `target` may proceed.
        Never silently permits destructive access to protected dirs/processes.
        """
        act = (action or "").strip().lower()
        self.refresh_if_changed()

        if act == "process_kill" and target and self.is_protected_process(target):
            self.memory.log_audit("permissions", act, target, "denied", "protected system process")
            return PermissionDecision(
                allowed=False,
                requires_confirmation=False,
                reason=f"'{target}' is a protected system process and cannot be terminated.",
                policy="deny",
            )

        if target and (destructive or act in ("file_delete", "file_move", "file_rename", "file_create", "folder_organize", "storage_cleanup", "code_modify")):
            if self.is_protected_path(target):
                self.memory.log_audit("permissions", act, target, "denied", "protected directory")
                return PermissionDecision(
                    allowed=False,
                    requires_confirmation=False,
                    reason=f"Access blocked: '{target}' is inside a protected system/user directory.",
                    policy="deny",
                )

        policy = self.policies.get(act, "confirm" if destructive else "allow")
        if policy == "deny":
            self.memory.log_audit("permissions", act, target, "denied", "policy=deny")
            return PermissionDecision(
                allowed=False,
                requires_confirmation=False,
                reason=f"Action '{act}' is denied by current permissions policy.",
                policy="deny",
            )
        if policy == "confirm":
            self.memory.log_audit("permissions", act, target, "confirm_required", "policy=confirm")
            return PermissionDecision(
                allowed=True,
                requires_confirmation=True,
                reason=f"Action '{act}' requires user confirmation.",
                policy="confirm",
            )

        self.memory.log_audit("permissions", act, target, "allowed", "policy=allow")
        return PermissionDecision(
            allowed=True,
            requires_confirmation=False,
            reason="Permitted.",
            policy="allow",
        )

    def format_summary(self) -> str:
        lines = [
            "AETHER PERMISSIONS STATUS",
            "-------------------------",
            "Policies:",
        ]
        for k in sorted(self.policies):
            lines.append(f"  • {k:<18}: {self.policies[k]}")
        lines.append(f"Protected Directories ({len(self.protected_dirs)}):")
        for d in self.protected_dirs[:10]:
            lines.append(f"  • {d}")
        lines.append(f"Protected Processes ({len(self.protected_processes)}):")
        lines.append("  " + ", ".join(sorted(self.protected_processes)[:15]))
        return "\n".join(lines)

    def format_audit_log(self, limit: int = 20) -> str:
        rows = self.memory.get_audit_logs(limit=limit)
        if not rows:
            return "No audit events recorded yet."
        lines = [f"RECENT AUDIT LOG ({len(rows)} entries):", "-----------------------------------"]
        for r in rows:
            ts = r["timestamp"][:19].replace("T", " ")
            lines.append(f"  [{ts}] {r['category']}:{r['action']} | {r['status']} | {r['target']} {r['details']}".strip())
        return "\n".join(lines)


def get_permissions(kernel: AetherKernel) -> "PermissionsManager":
    """
    The ONE shared PermissionsManager for this kernel. Every module should use this
    (or receive it as a constructor argument) so a permission change made anywhere
    is immediately seen everywhere.
    """
    pm = getattr(kernel, "_aether_permissions", None)
    if pm is None:
        pm = PermissionsManager(kernel)
        try:
            setattr(kernel, "_aether_permissions", pm)
        except Exception:
            pass
    return pm
