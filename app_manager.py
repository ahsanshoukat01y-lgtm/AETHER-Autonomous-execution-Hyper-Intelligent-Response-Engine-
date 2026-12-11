"""
AETHER - Autonomous Execution & Hyper-Intelligent Response Engine
app_manager.py — Stage 6: Application Manager
  • Installed application discovery (Start Menu, Registry App Paths, built-in map)
  • Search, launch, safe close (protects critical Windows processes)
  • Running app resource monitoring (CPU%, RAM MB)
  • Startup application inspection
  • Favourite applications management
"""

from __future__ import annotations

import os
import platform
import shutil
import subprocess
from pathlib import Path
from typing import Any, Optional

import psutil

from core import AetherKernel, Events, log
from permissions import PermissionsManager, get_permissions

IS_WIN = platform.system() == "Windows"


class ApplicationManager:
    """Discovers, launches, monitors, and safely closes applications."""

    def __init__(self, kernel: AetherKernel, permissions: Optional[PermissionsManager] = None):
        self.kernel = kernel
        self.cfg = kernel.config
        self.bus = kernel.bus
        self.memory = kernel.memory
        self.permissions = permissions or get_permissions(kernel)   # shared policy state
        self._cache: list[dict[str, str]] = []

    # ── Discovery ─────────────────────────────

    def discover_installed_apps(self, force_refresh: bool = False) -> list[dict[str, str]]:
        """Discover installed applications on Windows (Start Menu + Registry) or PATH."""
        if self._cache and not force_refresh:
            return list(self._cache)

        found: dict[str, dict[str, str]] = {}

        if IS_WIN:
            # 1) Start Menu shortcuts (.lnk)
            start_dirs = [
                Path(os.environ.get("ProgramData", r"C:\ProgramData")) / r"Microsoft\Windows\Start Menu\Programs",
                Path(os.environ.get("APPDATA", "")) / r"Microsoft\Windows\Start Menu\Programs",
            ]
            for sdir in start_dirs:
                if not sdir.exists():
                    continue
                for lnk in sdir.rglob("*.lnk"):
                    name = lnk.stem.strip()
                    key = name.lower()
                    if key and "uninstall" not in key and key not in found:
                        found[key] = {"name": name, "target": str(lnk), "source": "StartMenu"}

            # 2) Windows Registry App Paths
            try:
                import winreg
                for hive in (winreg.HKEY_LOCAL_MACHINE, winreg.HKEY_CURRENT_USER):
                    sub = r"SOFTWARE\Microsoft\Windows\CurrentVersion\App Paths"
                    try:
                        with winreg.OpenKey(hive, sub) as k:
                            i = 0
                            while True:
                                try:
                                    app_exe = winreg.EnumKey(k, i)
                                    i += 1
                                    with winreg.OpenKey(k, app_exe) as ak:
                                        val, _ = winreg.QueryValueEx(ak, "")
                                        clean_name = app_exe.removesuffix(".exe").removesuffix(".EXE")
                                        key = clean_name.lower()
                                        if val and key not in found:
                                            found[key] = {"name": clean_name, "target": str(val), "source": "Registry"}
                                except OSError:
                                    break
                    except OSError:
                        continue
            except Exception as exc:
                log.debug(f"App Paths registry scan error: {exc}")

        self._cache = sorted(found.values(), key=lambda d: d["name"].lower())
        return list(self._cache)

    def search_apps(self, query: str) -> list[dict[str, str]]:
        q = (query or "").strip().lower()
        apps = self.discover_installed_apps()
        if not q:
            return apps[:25]
        return [a for a in apps if q in a["name"].lower()][:25]

    def format_search_apps(self, query: str) -> str:
        matches = self.search_apps(query)
        if not matches:
            return f"No installed application matching '{query}' found in Start Menu or App Paths."
        lines = [f"Installed applications matching '{query}' ({len(matches)}):"]
        for m in matches[:15]:
            lines.append(f"  • {m['name']}  [{m['source']}]")
        return "\n".join(lines)

    # ── Launch & Safe Close ───────────────────

    def launch_app(self, name: str) -> str:
        """Launch via discovered target or fallback to PATH/shell."""
        q = (name or "").strip()
        if not q:
            raise ValueError("Application name required.")
        matches = self.search_apps(q)
        exact = next((m for m in matches if m["name"].lower() == q.lower()), None)
        chosen = exact or (matches[0] if matches else None)
        if chosen and IS_WIN:
            target = chosen["target"].strip('"')
            if Path(target).exists():
                os.startfile(target)  # type: ignore[attr-defined]
                self.memory.log_audit("app_manager", "launch", chosen["name"], "ok")
                self.bus.publish(Events.ACTION_COMPLETE, f"Launched {chosen['name']}")
                return f"Launching {chosen['name']}."
        exe = shutil.which(q)
        if exe:
            subprocess.Popen([exe])
            self.memory.log_audit("app_manager", "launch", q, "ok")
            return f"Launching {q}."
        raise FileNotFoundError(f"Application '{name}' not found.")

    def close_app(self, name: str) -> str:
        """Safely terminate a non-protected running application."""
        q = (name or "").strip()
        if not q:
            return "Please specify an application name to close."
        decision = self.permissions.check("process_kill", target=q, destructive=True)
        if not decision.allowed:
            return decision.reason

        base = q.lower().removesuffix(".exe")
        terminated = 0
        for proc in psutil.process_iter(["pid", "name"]):
            try:
                pname = (proc.info.get("name") or "")
                pbase = pname.lower().removesuffix(".exe")
                if pbase == base or base in pbase:
                    if self.permissions.is_protected_process(pname):
                        return f"'{pname}' is a protected system process — refusing to terminate."
                    proc.terminate()
                    terminated += 1
            except (psutil.NoSuchProcess, psutil.AccessDenied):
                continue

        if terminated > 0:
            self.memory.log_audit("app_manager", "close", q, "ok", f"terminated={terminated}")
            return f"Closed '{q}' ({terminated} process(es) terminated)."
        return f"No running process matching '{q}' was found."

    # ── Running Resource Monitor ──────────────

    def running_apps_usage(self, limit: int = 12) -> str:
        """Aggregate running processes by name with CPU% and RAM MB."""
        grouped: dict[str, dict[str, Any]] = {}
        for proc in psutil.process_iter(["name", "memory_info", "cpu_percent"]):
            try:
                name = proc.info.get("name") or "unknown"
                mem = proc.info.get("memory_info")
                rss_mb = (mem.rss / (1024 * 1024)) if mem else 0.0
                cpu = proc.info.get("cpu_percent") or 0.0
                entry = grouped.setdefault(name, {"name": name, "count": 0, "ram_mb": 0.0, "cpu": 0.0})
                entry["count"] += 1
                entry["ram_mb"] += rss_mb
                entry["cpu"] += cpu
            except (psutil.NoSuchProcess, psutil.AccessDenied):
                continue

        top = sorted(grouped.values(), key=lambda x: (-x["ram_mb"], -x["cpu"]))[:limit]
        if not top:
            return "No running processes retrieved."
        lines = ["TOP RUNNING APPLICATIONS (by RAM):", "------------------------------------"]
        for item in top:
            lines.append(
                f"  • {item['name']:<26} x{item['count']:<3} RAM: {item['ram_mb']:6.1f} MB | CPU: {item['cpu']:5.1f}%"
            )
        return "\n".join(lines)

    # ── Startup Apps ──────────────────────────

    def list_startup_apps(self) -> str:
        """Inspect user & machine startup entries (read-only)."""
        entries: list[str] = []
        if IS_WIN:
            try:
                import winreg
                for label, hive, sub in (
                    ("HKCU Run", winreg.HKEY_CURRENT_USER, r"Software\Microsoft\Windows\CurrentVersion\Run"),
                    ("HKLM Run", winreg.HKEY_LOCAL_MACHINE, r"Software\Microsoft\Windows\CurrentVersion\Run"),
                ):
                    try:
                        with winreg.OpenKey(hive, sub) as k:
                            idx = 0
                            while True:
                                try:
                                    name, val, _ = winreg.EnumValue(k, idx)
                                    idx += 1
                                    entries.append(f"  • [{label}] {name} → {val}")
                                except OSError:
                                    break
                    except OSError:
                        continue
            except Exception as exc:
                log.debug(f"Startup registry inspect error: {exc}")

            startup_dir = Path(os.environ.get("APPDATA", "")) / r"Microsoft\Windows\Start Menu\Programs\Startup"
            if startup_dir.exists():
                for item in startup_dir.iterdir():
                    entries.append(f"  • [Startup Folder] {item.name}")

        if not entries:
            return "No startup entries detected (or unavailable on this platform)."
        return "STARTUP APPLICATIONS:\n---------------------\n" + "\n".join(entries[:25])

    # ── Favourites ────────────────────────────

    def add_favorite(self, app_name: str) -> str:
        clean = (app_name or "").strip().lower()
        if not clean:
            raise ValueError("Application name required.")
        favs = list(getattr(self.cfg, "favorite_apps", []) or [])
        if clean not in favs:
            favs.append(clean)
            self.cfg.favorite_apps = favs
            self.cfg.save()
        return f"Added '{clean}' to favourite applications."

    def remove_favorite(self, app_name: str) -> str:
        clean = (app_name or "").strip().lower()
        favs = [f for f in (getattr(self.cfg, "favorite_apps", []) or []) if f.lower() != clean]
        self.cfg.favorite_apps = favs
        self.cfg.save()
        return f"Removed '{clean}' from favourite applications."

    def list_favorites(self) -> str:
        favs = list(getattr(self.cfg, "favorite_apps", []) or [])
        if not favs:
            return "No favourite applications configured yet."
        return "Favourite Applications: " + ", ".join(favs)
