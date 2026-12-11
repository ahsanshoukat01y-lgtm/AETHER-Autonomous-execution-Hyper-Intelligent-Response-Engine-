"""
AETHER - Autonomous Execution & Hyper-Intelligent Response Engine
actions.py — System action engine: files, apps, processes, volume, web, search

Author  : Senior Principal Software Architect
Version : 2.1.0
Python  : 3.10+
"""

from __future__ import annotations

import csv
import io
import os
import platform
import shutil
import subprocess
import threading
import time
import webbrowser
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Optional

import requests # pip install requests
import psutil

from core import AetherKernel, Events, log, with_retry

# ─────────────────────────────────────────────
#  PLATFORM DETECTION
# ─────────────────────────────────────────────

PLATFORM = platform.system()   # "Windows" | "Linux" | "Darwin"
IS_WIN   = PLATFORM == "Windows"
IS_MAC   = PLATFORM == "Darwin"
IS_LIN   = PLATFORM == "Linux"


# ─────────────────────────────────────────────
#  COMMAND EXECUTOR  (timeout-protected)
# ─────────────────────────────────────────────

def run_command(
    cmd: list[str],
    timeout: int = 15,
    capture: bool = True,
    shell: bool = False,
) -> tuple[int, str, str]:
    """
    Execute a subprocess command safely.
    Returns (returncode, stdout, stderr).
    """
    try:
        proc = subprocess.run(
            cmd,
            capture_output=capture,
            text=True,
            timeout=timeout,
            shell=shell,
            env=os.environ.copy(),
        )
        return proc.returncode, (proc.stdout or "").strip(), (proc.stderr or "").strip()
    except subprocess.TimeoutExpired:
        log.warning(f"Command timed out: {cmd}")
        return -1, "", "Command timed out."
    except FileNotFoundError as e:
        raise FileNotFoundError(f"Executable not found: {cmd[0]}") from e
    except Exception as exc:
        log.error(f"Command error: {exc}")
        return -1, "", str(exc)


# ─────────────────────────────────────────────
#  KNOWN FOLDERS  (OneDrive-aware on Windows)
# ─────────────────────────────────────────────

def known_folders() -> dict[str, Path]:
    """
    Resolve Desktop / Documents / Downloads / ... to folders that actually exist.
    On Windows with OneDrive backup the real Desktop is usually inside OneDrive.
    """
    home = Path.home()
    roots: list[Path] = []
    if IS_WIN:
        for var in ("OneDrive", "OneDriveConsumer", "OneDriveCommercial"):
            val = os.environ.get(var)
            if val:
                roots.append(Path(val))
        roots.append(home / "OneDrive")
    roots.append(home)

    result: dict[str, Path] = {"home": home}
    for key, folder in {
        "desktop": "Desktop", "documents": "Documents", "downloads": "Downloads",
        "pictures": "Pictures", "music": "Music", "videos": "Videos",
    }.items():
        chosen = home / folder
        for root in roots:
            candidate = root / folder
            if candidate.exists():
                chosen = candidate
                break
        result[key] = chosen
    return result


# ─────────────────────────────────────────────
#  APP / PROCESS TABLES
# ─────────────────────────────────────────────

_WIN_APPS: dict[str, str] = {
    "notepad": "notepad", "calculator": "calc", "calc": "calc", "paint": "mspaint",
    "cmd": "cmd", "command prompt": "cmd", "terminal": "wt", "powershell": "powershell",
    "task manager": "taskmgr", "control panel": "control", "settings": "ms-settings:",
    "explorer": "explorer", "file explorer": "explorer", "snipping tool": "snippingtool",
    "chrome": "chrome", "google chrome": "chrome", "edge": "msedge", "microsoft edge": "msedge",
    "firefox": "firefox", "word": "winword", "excel": "excel", "powerpoint": "powerpnt",
    "outlook": "outlook", "vscode": "code", "vs code": "code", "visual studio code": "code",
    "spotify": "spotify", "whatsapp": "whatsapp:", "discord": "discord", "teams": "msteams:",
    "camera": "microsoft.windows.camera:", "clock": "ms-clock:",
}
_MAC_APPS: dict[str, str] = {
    "chrome": "Google Chrome", "safari": "Safari", "firefox": "Firefox", "notes": "Notes",
    "calculator": "Calculator", "terminal": "Terminal", "vscode": "Visual Studio Code",
    "vs code": "Visual Studio Code", "spotify": "Spotify", "settings": "System Settings",
}
_LIN_APPS: dict[str, str] = {
    "chrome": "google-chrome", "firefox": "firefox", "calculator": "gnome-calculator",
    "terminal": "gnome-terminal", "vscode": "code", "vs code": "code", "files": "nautilus",
}

_PROC_ALIASES: dict[str, str] = {
    "chrome": "chrome.exe", "google chrome": "chrome.exe", "edge": "msedge.exe",
    "firefox": "firefox.exe", "notepad": "notepad.exe", "vscode": "Code.exe", "code": "Code.exe",
    "word": "WINWORD.EXE", "excel": "EXCEL.EXE", "powerpoint": "POWERPNT.EXE",
    "spotify": "Spotify.exe", "discord": "Discord.exe", "calculator": "CalculatorApp.exe",
    "calc": "CalculatorApp.exe", "paint": "mspaint.exe", "teams": "ms-teams.exe",
}
_PROTECTED = {
    "system", "system idle process", "csrss", "wininit", "winlogon", "services", "lsass",
    "smss", "svchost", "dwm", "init", "systemd", "kernel_task", "launchd",
}

_SKIP_DIRS = {
    "$recycle.bin", "system volume information", "windows", "program files",
    "program files (x86)", "programdata", "appdata", "node_modules", "__pycache__",
    "proc", "sys", "dev", "run", "snap", "lib", "lib64", "bin", "sbin", "usr", "etc", "var", "boot",
}


# ─────────────────────────────────────────────
#  ACTION ENGINE
# ─────────────────────────────────────────────

class ActionEngine:
    """
    Executes all system-level, file-level, and web actions.
    Each method returns a human-readable string response.
    """

    def __init__(self, kernel: AetherKernel):
        self.kernel = kernel
        self.cfg    = kernel.config
        self.bus    = kernel.bus
        self._permissions = None
        self._apps = None
        self._storage = None
        self._backup = None
        self._ransomware = None
        self._security = None
        self._autolock = None
        self._productivity = None
        self._coder = None

    @property
    def permissions(self):
        if self._permissions is None:
            from permissions import get_permissions
            self._permissions = get_permissions(self.kernel)      # shared with every other module
        return self._permissions

    @property
    def apps(self):
        if self._apps is None:
            from app_manager import ApplicationManager
            self._apps = ApplicationManager(self.kernel, permissions=self.permissions)
        return self._apps

    @property
    def storage(self):
        if self._storage is None:
            from storage_manager import StorageManager
            self._storage = StorageManager(self.kernel, permissions=self.permissions)
        return self._storage

    @property
    def backup(self):
        if self._backup is None:
            from backup_manager import BackupManager
            self._backup = BackupManager(self.kernel, permissions=self.permissions)
        return self._backup

    @property
    def ransomware(self):
        if self._ransomware is None:
            from security import RansomwareDetector
            self._ransomware = RansomwareDetector(self.kernel)
        return self._ransomware

    @property
    def security(self):
        if self._security is None:
            from security import SecurityGuard
            self._security = SecurityGuard(self.kernel, ransomware=self.ransomware)
        return self._security

    @property
    def autolock(self):
        if self._autolock is None:
            from security import AutoLockManager
            self._autolock = AutoLockManager(self.kernel, permissions=self.permissions)
        return self._autolock

    def start_security_services(self) -> None:
        """
        Called once at startup. Creates the Auto-Lock manager so it is listening for REAL ransomware
        alerts, and starts folder monitoring ONLY if the user already configured watch folders.
        Auto-Lock itself stays OFF unless the user enabled it. Never raises.
        """
        try:
            _ = self.autolock
            if getattr(self.kernel.config, "ransomware_watch_dirs", None):
                self.ransomware.start_monitoring()
        except Exception as exc:
            log.warning(f"Security services could not start: {exc}")

    @property
    def productivity(self):
        if self._productivity is None:
            from productivity import ProductivityAssistant
            self._productivity = ProductivityAssistant(self.kernel, engine=self)
        return self._productivity

    @property
    def coder(self):
        if self._coder is None:
            from coding_assistant import CodingAssistant
            self._coder = CodingAssistant(self.kernel, permissions=self.permissions)
        return self._coder

    # ═══════════════════════════════════════════
    #  HELPERS
    # ═══════════════════════════════════════════

    @staticmethod
    def _clean(path: str) -> str:
        return (path or "").strip().strip("\"'")

    def _shortcut(self, name: str) -> Optional[Path]:
        lower = (name or "").lower().strip()
        normalized = " ".join(lower.replace(":", "").split())

        # AETHER_WINDOWS_SPECIAL_LOCATIONS_PATCH
        # Resolve common C: and D: drive phrases as real filesystem paths.
        if IS_WIN:
            drive_aliases = {
                "c": "C:\\",
                "c drive": "C:\\",
                "drive c": "C:\\",
                "d": "D:\\",
                "d drive": "D:\\",
                "drive d": "D:\\",
            }
            drive_path = drive_aliases.get(normalized)
            if drive_path:
                target_path = Path(drive_path)
                if target_path.exists():
                    return target_path

        folders = known_folders()
        if lower in folders:
            return folders[lower]

        for key, resolved in folders.items():
            if key != "home" and key in lower.split():
                return resolved

        if lower in ("~", "home folder", "home directory"):
            return folders["home"]

        return None

    @staticmethod
    def _launch(path: Path | str) -> None:
        """Open a file/folder/URI with the OS default handler."""
        if IS_WIN:
            os.startfile(str(path))  # type: ignore[attr-defined]
        elif IS_MAC:
            run_command(["open", str(path)])
        else:
            run_command(["xdg-open", str(path)])

    # ═══════════════════════════════════════════
    #  FILE OPERATIONS
    # ═══════════════════════════════════════════

    def open_file(self, path: str) -> str:
        """Open a file or directory with the system's default handler."""
        path = self._clean(path)
        if not path:
            raise ValueError("No path provided.")

        target = Path(path).expanduser()
        if not target.exists():
            resolved = self._shortcut(path)
            if resolved is None:
                raise FileNotFoundError(f"Path not found: {path}")
            target = resolved

        log.info(f"Opening: {target}")
        self._launch(target)
        self.bus.publish(Events.ACTION_COMPLETE, f"Opened {target.name or target}")
        return f"Opened '{target.name or target}' for you."

    def open_app(self, name: str) -> str:
        """Launch an application — or open a known folder / path if that's what was meant."""
        name = self._clean(name)
        if not name:
            raise ValueError("No application name provided.")
        key = name.lower()
        if key.endswith(".exe"):
            key = key[:-4]

        # Open Windows This PC as a shell location, not as an application.
        if IS_WIN and key in ("this pc", "my computer", "computer"):
            subprocess.Popen(["explorer.exe", "shell:MyComputerFolder"])
            self.bus.publish(Events.ACTION_COMPLETE, "Opened This PC")
            return "Opened This PC for you."

        # A folder shortcut ("open downloads") or an existing path?
        shortcut = self._shortcut(key)
        if shortcut is not None:
            log.info(f"Opening folder: {shortcut}")
            self._launch(shortcut)
            return f"Opened '{shortcut.name}' for you."
        if Path(name).expanduser().exists():
            return self.open_file(name)

        self.bus.publish(Events.ACTION_STARTED, f"Launching {name}")

        if IS_WIN:
            cmd = _WIN_APPS.get(key, key)
            try:
                os.startfile(cmd)  # type: ignore[attr-defined]
            except OSError:
                exe = shutil.which(cmd)
                if not exe:
                    raise FileNotFoundError(f"Application not found: {name}")
                subprocess.Popen([exe])
        elif IS_MAC:
            app = _MAC_APPS.get(key, name)
            code, _, err = run_command(["open", "-a", app])
            if code != 0:
                raise FileNotFoundError(f"Application not found: {name} ({err})")
        else:
            cmd = _LIN_APPS.get(key, key)
            exe = shutil.which(cmd)
            if not exe:
                raise FileNotFoundError(f"Application not found: {name}")
            subprocess.Popen([exe], start_new_session=True,
                             stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)

        self.bus.publish(Events.ACTION_COMPLETE, f"Launched {name}")
        return f"Launching {name}."

    def find_file(self, name: str, search_path: str = "", deep: bool = False) -> str:
        """Search for a file by name — your own folders first, then the configured drives."""
        name = self._clean(name)
        if not name:
            return "Please specify a file name to search for."
        log.info(f"Searching for: {name}")

        pattern = name.lower()
        results: list[Path] = []
        limit = 10

        def walk(root: Path, max_depth: int, stop: threading.Event) -> None:
            base = str(root).rstrip("\\/").count(os.sep)
            for dirpath, dirnames, filenames in os.walk(str(root), topdown=True, onerror=lambda e: None):
                if stop.is_set() or len(results) >= limit:
                    return
                depth = dirpath.rstrip("\\/").count(os.sep) - base
                if depth >= max_depth:
                    dirnames[:] = []
                else:
                    dirnames[:] = [d for d in dirnames
                                   if d.lower() not in _SKIP_DIRS and not d.startswith(".")]
                for entry in dirnames + filenames:
                    if pattern in entry.lower():
                        results.append(Path(dirpath) / entry)
                        if len(results) >= limit:
                            return

        # ── Explicit search path ──────────────
        if search_path and Path(search_path).exists():
            stop = threading.Event()
            timer = threading.Timer(20.0, stop.set)
            timer.start()
            walk(Path(search_path), 12, stop)
            timer.cancel()
        else:
            # ── Stage 1: the user's own folders (fast) ──
            folders = known_folders()
            seen: set[str] = set()
            stage1: list[Path] = []
            for key in ("desktop", "documents", "downloads", "pictures", "music", "videos"):
                p = folders[key]
                if p.exists() and str(p) not in seen:
                    seen.add(str(p))
                    stage1.append(p)
            stop = threading.Event()
            timer = threading.Timer(8.0, stop.set)
            timer.start()
            for root in stage1:
                walk(root, 8, stop)
                if results or stop.is_set():
                    break
            timer.cancel()

            # ── Stage 2: configured drives, in parallel ──
            if not results:
                roots: list[Path] = []
                seen_roots: set[str] = set()
                for r in self.cfg.search_drives:
                    p = Path(r)
                    if p.exists():
                        key = str(p.resolve()).lower()
                        if key not in seen_roots:
                            seen_roots.add(key)
                            roots.append(p)
                stop = threading.Event()
                timer = threading.Timer(30.0 if deep else 15.0, stop.set)
                timer.start()
                pool = ThreadPoolExecutor(max_workers=max(1, len(roots)))
                try:
                    futures = [pool.submit(walk, r, 20 if deep else 6, stop) for r in roots]
                    for f in futures:
                        try:
                            f.result(timeout=(31.0 if deep else 16.0))
                        except Exception:
                            stop.set()
                            break
                finally:
                    stop.set()
                    timer.cancel()
                    pool.shutdown(wait=False, cancel_futures=True)

        if not results:
            self.kernel.memory.record_file_op("search", name, search_path or "auto", "not_found")
            return f"No file matching '{name}' found. Check spelling or connect additional drives."

        self.kernel.memory.record_file_op("search", name, str(results[0]), f"found:{len(results)}")
        lines = [f"  › {p}" for p in results[:limit]]
        return f"Found {len(results)} match(es) for '{name}':\n" + "\n".join(lines)

    def advanced_search(
        self,
        name: str = "",
        extension: str = "",
        content_query: str = "",
        search_path: str = "",
    ) -> str:
        """
        Advanced file search supporting filename partial match, extension filter (.pdf, .txt),
        and safe text content search (.txt, .md, .csv, .log, .py, .json).
        """
        name = self._clean(name)
        ext = (extension or "").strip().lower()
        if ext and not ext.startswith("."):
            ext = "." + ext
        c_query = (content_query or "").strip().lower()

        roots: list[Path] = []
        if search_path:
            resolved = self._shortcut(search_path) or Path(search_path).expanduser()
            if not resolved.exists():
                raise FileNotFoundError(f"Search folder not found: {search_path}")
            roots = [resolved]
        else:
            folders = known_folders()
            roots = [folders[k] for k in ("desktop", "documents", "downloads") if folders[k].exists()]

        text_exts = {".txt", ".md", ".csv", ".log", ".py", ".json"}
        matches: list[Path] = []
        limit = 20

        for root in roots:
            for dirpath, dirnames, filenames in os.walk(str(root), topdown=True, onerror=lambda e: None):
                dirnames[:] = [d for d in dirnames if d.lower() not in _SKIP_DIRS and not d.startswith(".")]
                for fn in filenames:
                    fp = Path(dirpath) / fn
                    if ext and fp.suffix.lower() != ext:
                        continue
                    if name and name.lower() not in fn.lower():
                        continue
                    if c_query:
                        if fp.suffix.lower() not in text_exts:
                            continue
                        try:
                            if fp.stat().st_size > 1024 * 1024:
                                continue
                            txt = fp.read_text(encoding="utf-8-sig", errors="ignore").lower()
                            if c_query not in txt:
                                continue
                        except OSError:
                            continue
                    matches.append(fp)
                    if len(matches) >= limit:
                        break
                if len(matches) >= limit:
                    break
            if len(matches) >= limit:
                break

        desc = " ".join(p for p in (name, ext, f"content:{c_query}" if c_query else "") if p) or "files"
        self.kernel.memory.record_file_op("advanced_search", desc, str(roots[0]) if roots else "", f"found:{len(matches)}")
        if not matches:
            return f"No files matched ({desc}) in {', '.join(str(r) for r in roots)}."
        lines = [f"  › {p}" for p in matches]
        return f"Found {len(matches)} match(es) ({desc}):\n" + "\n".join(lines)

    def _resolve_existing_path(self, raw: str) -> Path:
        cleaned = self._clean(raw)
        if not cleaned:
            raise ValueError("No path provided.")
        target = self._shortcut(cleaned) or Path(cleaned).expanduser()
        if not target.exists() and not target.is_absolute():
            folders = known_folders()
            for key in ("desktop", "downloads", "documents"):
                cand = folders[key] / cleaned
                if cand.exists():
                    return cand
        if not target.exists():
            raise FileNotFoundError(f"Path not found: {raw}")
        return target

    def copy_file(self, source: str, destination: str) -> str:
        """Copy a file or folder safely, respecting protected directories."""
        src = self._resolve_existing_path(source)
        dst_raw = self._clean(destination)
        if not dst_raw:
            raise ValueError("Destination path required.")
        dst = self._shortcut(dst_raw) or Path(dst_raw).expanduser()
        if not dst.is_absolute():
            dst = src.parent / dst
        decision = self.permissions.check("file_copy", str(dst), destructive=False)
        if not decision.allowed:
            return decision.reason

        if dst.exists() and dst.is_dir():
            dst = dst / src.name
        dst.parent.mkdir(parents=True, exist_ok=True)
        if src.is_dir():
            shutil.copytree(src, dst, dirs_exist_ok=True)
        else:
            shutil.copy2(src, dst)
        self.kernel.memory.record_file_op("copy", str(src), str(dst), "ok")
        self.kernel.memory.log_audit("file", "copy", f"{src} -> {dst}", "ok")
        return f"Copied '{src.name}' to '{dst}'."

    def move_file(self, source: str, destination: str) -> str:
        """Move a file or folder safely, respecting protected directories."""
        src = self._resolve_existing_path(source)
        dst_raw = self._clean(destination)
        if not dst_raw:
            raise ValueError("Destination path required.")
        dst = self._shortcut(dst_raw) or Path(dst_raw).expanduser()
        if not dst.is_absolute():
            dst = src.parent / dst
        for p_check in (src, dst):
            dec = self.permissions.check("file_move", str(p_check), destructive=True)
            if not dec.allowed:
                return dec.reason

        if dst.exists() and dst.is_dir():
            dst = dst / src.name
        dst.parent.mkdir(parents=True, exist_ok=True)
        shutil.move(str(src), str(dst))
        self.kernel.memory.record_file_op("move", str(src), str(dst), "ok")
        self.kernel.memory.log_audit("file", "move", f"{src} -> {dst}", "ok")
        return f"Moved '{src.name}' to '{dst}'."

    def rename_file(self, source: str, new_name: str) -> str:
        """Rename a file or folder inside its current directory."""
        src = self._resolve_existing_path(source)
        clean_new = self._clean(new_name)
        if not clean_new or any(sep in clean_new for sep in ("/", "\\")):
            raise ValueError("Provide a valid new file/folder name (without path separators).")
        dst = src.parent / clean_new
        dec = self.permissions.check("file_rename", str(src), destructive=True)
        if not dec.allowed:
            return dec.reason
        if dst.exists():
            raise FileExistsError(f"Target '{dst.name}' already exists.")
        src.rename(dst)
        self.kernel.memory.record_file_op("rename", str(src), str(dst), "ok")
        self.kernel.memory.log_audit("file", "rename", f"{src} -> {dst}", "ok")
        return f"Renamed '{src.name}' to '{dst.name}'."

    def organize_folder(self, folder: str, dry_run: bool = False) -> str:
        """Organize files in a folder into category subfolders (Documents, Images, Audio, Video, Archives, Code, Others)."""
        target = self._resolve_existing_path(folder)
        if not target.is_dir():
            raise NotADirectoryError(f"'{target}' is not a folder.")
        dec = self.permissions.check("folder_organize", str(target), destructive=True)
        if not dec.allowed:
            return dec.reason

        categories = {
            "Documents": {".pdf", ".doc", ".docx", ".txt", ".md", ".csv", ".xlsx", ".pptx", ".log"},
            "Images":    {".png", ".jpg", ".jpeg", ".gif", ".bmp", ".webp", ".svg"},
            "Audio":     {".mp3", ".wav", ".flac", ".aac", ".ogg", ".m4a"},
            "Video":     {".mp4", ".mkv", ".avi", ".mov", ".wmv"},
            "Archives":  {".zip", ".rar", ".7z", ".tar", ".gz"},
            "Code":      {".py", ".js", ".ts", ".html", ".css", ".json", ".yaml", ".yml", ".sql"},
        }
        plan: list[tuple[Path, Path]] = []
        for item in target.iterdir():
            if not item.is_file():
                continue
            ext = item.suffix.lower()
            cat = next((k for k, exts in categories.items() if ext in exts), "Others")
            dst = target / cat / item.name
            plan.append((item, dst))

        if not plan:
            return f"No loose files to organize in '{target}'."

        if dry_run:
            lines = [f"ORGANIZE PREVIEW for '{target}' ({len(plan)} file(s)):"]
            for src, dst in plan[:20]:
                lines.append(f"  • {src.name} -> {dst.parent.name}/{dst.name}")
            return "\n".join(lines)

        moved = 0
        for src, dst in plan:
            dst.parent.mkdir(parents=True, exist_ok=True)
            if not dst.exists():
                shutil.move(str(src), str(dst))
                moved += 1
        self.kernel.memory.record_file_op("organize", str(target), str(target), f"moved:{moved}")
        self.kernel.memory.log_audit("file", "organize", str(target), "ok", f"moved={moved}")
        return f"Organized '{target.name}': moved {moved} file(s) into category folders."

    def file_operation_history(self, limit: int = 15) -> str:
        rows = self.kernel.memory.get_file_ops(limit=limit)
        if not rows:
            return "No file operations recorded yet."
        lines = [f"RECENT FILE OPERATIONS ({len(rows)}):"]
        for r in rows:
            ts = r["timestamp"][:19].replace("T", " ")
            lines.append(f"  [{ts}] {r['operation']}: {r['source']} -> {r['destination']} ({r['status']})")
        return "\n".join(lines)

    def delete_file(self, path: str) -> str:
        """
        Delete a file/folder by moving it to the Recycle Bin / Trash.
        Voice-driven deletion is never permanent: without send2trash we refuse.
        """
        path = self._clean(path)
        if not path:
            raise ValueError("No path provided.")
        target = self._shortcut(path) or Path(path).expanduser()
        if not target.exists():
            raise FileNotFoundError(path)

        dec = self.permissions.check("file_delete", str(target), destructive=True)
        if not dec.allowed:
            return dec.reason

        try:
            import send2trash  # pip install send2trash
        except ImportError:
            return ("For safety I only delete via the Recycle Bin, and 'send2trash' isn't installed. "
                    "Run: pip install send2trash")

        send2trash.send2trash(str(target))
        self.kernel.memory.record_file_op("delete", str(target), "Recycle Bin", "ok")
        self.kernel.memory.log_audit("file", "delete", str(target), "ok", "moved to Recycle Bin")
        return f"'{target.name}' moved to the Recycle Bin."

    def create_file(self, path: str, content: str = "", location: str = "") -> str:
        """Create a new file or directory (relative paths go to Desktop unless a location is given)."""
        path = self._clean(path)
        if not path:
            raise ValueError("No file name provided.")

        target = Path(path).expanduser()
        if not target.is_absolute():
            base = known_folders().get(location.lower()) if location else None
            target = (base or known_folders()["desktop"]) / target

        if path.endswith(("/", "\\")) or not target.suffix:
            target.mkdir(parents=True, exist_ok=True)
            return f"Folder '{target.name}' created at {target.parent}."

        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(content, encoding="utf-8")
        return f"File '{target.name}' created at {target.parent}."

    def read_file(self, path: str) -> str:
        'Read a small text file without executing it.'
        raw = str(path or "").strip().strip('"').strip("'")
        if not raw:
            return "Please provide the file name or path."

        target = self._shortcut(raw) or Path(raw).expanduser()
        if not target.is_absolute() and len(target.parts) == 1:
            folders = known_folders()
            for key in ("desktop", "downloads", "documents"):
                folder = folders.get(key)
                if folder:
                    candidate = Path(folder) / target
                    if candidate.is_file():
                        target = candidate
                        break

        allowed = {".txt", ".md", ".csv", ".log"}
        if target.suffix.lower() not in allowed:
            return "For safety, I can read only .txt, .md, .csv, and .log files."
        if not target.exists():
            return f"File not found: {raw}"
        if not target.is_file():
            return f"'{target}' is a folder, not a file."

        try:
            size = target.stat().st_size
            if size > 1024 * 1024:
                return "This file is larger than the 1 MB reading limit."
            content = target.read_text(encoding="utf-8-sig", errors="replace")
        except OSError as exc:
            return f"Could not read the file: {exc}"

        if not content:
            return f"'{target.name}' is empty."
        limit = 12000
        if len(content) > limit:
            content = content[:limit] + "\n\n[Output shortened to 12,000 characters.]"
        return f"Contents of '{target.name}':\n\n{content}"

    def list_directory(self, path: str = ".") -> str:
        """List contents of a directory (Desktop when no path is given)."""
        path = self._clean(path)
        if path in ("", "."):
            target = known_folders()["desktop"]
        else:
            target = self._shortcut(path) or Path(path).expanduser()

        if not target.exists():
            raise FileNotFoundError(f"Directory not found: {path}")
        if not target.is_dir():
            return f"'{target}' is a file, not a folder."

        items = sorted(target.iterdir(), key=lambda x: (not x.is_dir(), x.name.lower()))
        if not items:
            return f"'{target}' is empty."

        lines = []
        for item in items[:50]:
            icon = "📁" if item.is_dir() else "📄"
            try:
                size = f"  ({item.stat().st_size:,} B)" if item.is_file() else ""
            except OSError:
                size = ""
            lines.append(f"  {icon} {item.name}{size}")

        more = f"\n  … and {len(items) - 50} more" if len(items) > 50 else ""
        return f"Contents of '{target}' ({len(items)} items):\n" + "\n".join(lines) + more

    # ═══════════════════════════════════════════
    #  SYSTEM CONTROL
    # ═══════════════════════════════════════════

    def set_volume(
        self,
        level: Optional[int] = None,
        direction: Optional[str] = None,
        mute: bool = False,
        unmute: bool = False,
    ) -> str:
        """Control system volume — cross-platform."""
        if IS_WIN:
            return self._set_volume_windows(level, direction, mute, unmute)
        elif IS_MAC:
            return self._set_volume_mac(level, direction, mute, unmute)
        return self._set_volume_linux(level, direction, mute, unmute)

    def _set_volume_windows(self, level, direction, mute, unmute) -> str:
        try:
            from ctypes import cast, POINTER
            import comtypes                                     # pip install comtypes
            from comtypes import CLSCTX_ALL
            from pycaw.pycaw import AudioUtilities, IAudioEndpointVolume  # pip install pycaw
        except ImportError:
            if level is not None:   # fallback: nircmd if installed
                val = int(level / 100 * 65535)
                try:
                    run_command(["nircmd", "setsysvolume", str(val)])
                    return f"Volume set to {level}%."
                except FileNotFoundError:
                    pass
            return "Install 'pycaw' and 'comtypes' for volume control on Windows:  pip install pycaw comtypes"

        try:
            comtypes.CoInitialize()          # this runs on a worker thread
        except Exception:
            pass
        try:
            speakers = AudioUtilities.GetSpeakers()
            volume = getattr(speakers, "EndpointVolume", None)      # newer pycaw
            if volume is None:                                       # older pycaw
                interface = speakers.Activate(IAudioEndpointVolume._iid_, CLSCTX_ALL, None)
                volume = cast(interface, POINTER(IAudioEndpointVolume))

            if mute:
                volume.SetMute(1, None)
                return "System muted."
            if unmute:
                volume.SetMute(0, None)
                return "System unmuted."

            current = volume.GetMasterVolumeLevelScalar()
            if level is not None:
                new_level = max(0.0, min(1.0, level / 100.0))
            elif direction == "up":
                new_level = min(1.0, current + 0.1)
            elif direction == "down":
                new_level = max(0.0, current - 0.1)
            else:
                return f"Current volume: {int(round(current * 100))}%"

            volume.SetMute(0, None)
            volume.SetMasterVolumeLevelScalar(new_level, None)
            return f"Volume set to {int(round(new_level * 100))}%."
        except Exception as exc:
            log.error(f"Volume control failed: {exc}")
            return f"Couldn't change the volume: {exc}"
        finally:
            try:
                comtypes.CoUninitialize()
            except Exception:
                pass

    def _set_volume_mac(self, level, direction, mute, unmute) -> str:
        if mute:
            run_command(["osascript", "-e", "set volume output muted true"])
            return "System muted."
        if unmute:
            run_command(["osascript", "-e", "set volume output muted false"])
            return "System unmuted."
        if level is not None:
            vol = max(0, min(100, level))
            run_command(["osascript", "-e", f"set volume output volume {vol}"])
            return f"Volume set to {vol}%."
        if direction == "up":
            run_command(["osascript", "-e", "set volume output volume (output volume of (get volume settings) + 10)"])
            return "Volume increased."
        if direction == "down":
            run_command(["osascript", "-e", "set volume output volume (output volume of (get volume settings) - 10)"])
            return "Volume decreased."
        return "Specify volume level or direction."

    def _set_volume_linux(self, level, direction, mute, unmute) -> str:
        if mute:
            run_command(["amixer", "-q", "set", "Master", "mute"])
            return "System muted."
        if unmute:
            run_command(["amixer", "-q", "set", "Master", "unmute"])
            return "System unmuted."
        if level is not None:
            run_command(["amixer", "-q", "set", "Master", f"{level}%"])
            return f"Volume set to {level}%."
        if direction == "up":
            run_command(["amixer", "-q", "set", "Master", "10%+"])
            return "Volume increased."
        if direction == "down":
            run_command(["amixer", "-q", "set", "Master", "10%-"])
            return "Volume decreased."
        return "Specify volume level or direction."

    def shutdown_system(self) -> str:
        log.warning("System shutdown requested!")
        if IS_WIN:
            run_command(["shutdown", "/s", "/t", "30"])
            return "System will shut down in 30 seconds. Say 'cancel shutdown' or run 'shutdown /a' to cancel."
        run_command(["shutdown", "-h", "+1"])
        return "System shutdown scheduled in 1 minute."

    def restart_system(self) -> str:
        log.warning("System restart requested!")
        if IS_WIN:
            run_command(["shutdown", "/r", "/t", "30"])
            return "Restarting in 30 seconds. Run 'shutdown /a' to cancel."
        run_command(["shutdown", "-r", "+1"])
        return "Restarting in 1 minute."

    # ═══════════════════════════════════════════
    #  PROCESS MANAGEMENT
    # ═══════════════════════════════════════════

    def list_processes(self) -> str:
        """Return a short list of running processes."""
        if IS_WIN:
            code, out, _ = run_command(["tasklist", "/FO", "CSV", "/NH"], timeout=10)
            if code == 0 and out:
                counts: dict[str, int] = {}
                mem: dict[str, str] = {}
                for row in csv.reader(io.StringIO(out)):
                    if len(row) >= 5:
                        counts[row[0]] = counts.get(row[0], 0) + 1
                        mem.setdefault(row[0], row[4])
                names = sorted(counts, key=lambda n: (-counts[n], n.lower()))[:25]
                lines = [f"  • {n:<30} ×{counts[n]:<3} {mem[n]}" for n in names]
                return f"Running processes ({len(counts)} distinct):\n" + "\n".join(lines)
        else:
            code, out, _ = run_command(["ps", "aux", "--sort=-%cpu"], timeout=10)
            if code == 0:
                lines = out.strip().split("\n")[1:21]  # skip header
                return "Top processes:\n" + "\n".join(f"  • {l}" for l in lines)

        return "Could not retrieve process list."

    def kill_process(self, name: str) -> str:
        """Terminate a process by name (respecting protected system processes)."""
        name = (name or "").strip()
        if not name:
            return "Please specify a process name."
        base = name.lower().removesuffix(".exe")
        if base in _PROTECTED or self.permissions.is_protected_process(name):
            self.kernel.memory.log_audit("process", "kill", name, "denied", "protected process")
            return f"'{name}' is a protected system process — I won't touch it."

        if IS_WIN:
            image = _PROC_ALIASES.get(base, name if name.lower().endswith(".exe") else f"{name}.exe")
            code, _, err = run_command(["taskkill", "/F", "/IM", image])
        else:
            code, _, err = run_command(["pkill", "-f", name])

        if code == 0:
            self.kernel.memory.log_audit("process", "kill", name, "ok")
            return f"Process '{name}' terminated."
        return f"Could not terminate '{name}': {err or 'not found'}"

    # ═══════════════════════════════════════════
    #  WEB & SEARCH
    # ═══════════════════════════════════════════

    @with_retry(max_attempts=3, delay=2.0,
                exceptions=(requests.exceptions.Timeout,
                            requests.exceptions.ReadTimeout,
                            requests.exceptions.ConnectionError))
    def web_search(self, query: str, engine: str = "") -> str:
        """
        Search the web. Tries the DuckDuckGo Instant Answer API (no key) first and
        falls back to opening the browser (Google when the user asked for it).
        """
        if not query:
            return "Please specify a search query."
        log.info(f"Web search: {query}")
        encoded = requests.utils.quote(query)

        if engine in ("google", "bing", "youtube"):
            urls = {
                "google":  f"https://www.google.com/search?q={encoded}",
                "bing":    f"https://www.bing.com/search?q={encoded}",
                "youtube": f"https://www.youtube.com/results?search_query={encoded}",
            }
            webbrowser.open(urls[engine])
            return f"Searching {engine.title()} for '{query}'."

        try:
            resp = requests.get(
                "https://api.duckduckgo.com/",
                params={"q": query, "format": "json", "no_redirect": "1", "no_html": "1"},
                timeout=8,
            )
            resp.raise_for_status()
            data = resp.json()
            result = data.get("Answer", "") or data.get("AbstractText", "")
            if result:
                return f"Here's what I found:\n{str(result)[:600]}"
        except Exception:
            pass  # fall through to the browser

        webbrowser.open(f"https://duckduckgo.com/?q={encoded}")
        return f"Opened a DuckDuckGo search for '{query}' in your browser."

    def open_url(self, url: str) -> str:
        """Open a URL in the default browser."""
        if not url:
            return "Please provide a URL."
        url = url.strip()
        if not url.lower().startswith("http"):
            url = "https://" + url
        webbrowser.open(url)
        return f"Opened '{url}' in your browser."

    def get_health_metrics(self) -> dict:
        """Collect structured live PC health metrics, alerts, temperature (if supported), and top processes."""
        cpu = psutil.cpu_percent(interval=0.3)
        memory = psutil.virtual_memory()
        disk_path = Path.home().anchor or str(Path.home())
        disk = psutil.disk_usage(disk_path)

        uptime_seconds = max(0, int(time.time() - psutil.boot_time()))
        days, remainder = divmod(uptime_seconds, 86400)
        hours, remainder = divmod(remainder, 3600)
        minutes, _ = divmod(remainder, 60)
        uptime = f"{days}d {hours}h {minutes}m"

        battery_pct: Optional[float] = None
        battery_text = "Not detected (desktop or unsupported device)"
        try:
            battery = psutil.sensors_battery()
            if battery is not None:
                battery_pct = float(battery.percent)
                status = "Charging" if battery.power_plugged else "Not charging"
                battery_text = f"{battery.percent:.0f}% - {status}"
        except (AttributeError, OSError):
            battery_text = "Information unavailable"

        temp_text = "Unsupported on this platform/hardware"
        try:
            temps = psutil.sensors_temperatures() if hasattr(psutil, "sensors_temperatures") else None
            if temps:
                readings = [e.current for arr in temps.values() for e in arr if getattr(e, "current", None)]
                if readings:
                    temp_text = f"{max(readings):.1f} °C"
        except Exception:
            pass

        top_procs: list[dict] = []
        try:
            procs = []
            for p in psutil.process_iter(["name", "memory_percent", "cpu_percent"]):
                try:
                    procs.append({
                        "name": p.info.get("name") or "unknown",
                        "ram_pct": float(p.info.get("memory_percent") or 0.0),
                        "cpu_pct": float(p.info.get("cpu_percent") or 0.0),
                    })
                except (psutil.NoSuchProcess, psutil.AccessDenied):
                    continue
            procs.sort(key=lambda x: (-x["ram_pct"], -x["cpu_pct"]))
            top_procs = procs[:5]
        except Exception:
            pass

        cpu_thresh = float(getattr(self.cfg, "health_cpu_threshold", 85.0))
        ram_thresh = float(getattr(self.cfg, "health_ram_threshold", 85.0))
        disk_thresh = float(getattr(self.cfg, "health_disk_threshold", 90.0))

        alerts: list[str] = []
        if cpu >= cpu_thresh:
            alerts.append(f"High CPU usage alert: {cpu:.1f}% (threshold {cpu_thresh:.0f}%)")
        if memory.percent >= ram_thresh:
            alerts.append(f"High RAM usage alert: {memory.percent:.1f}% (threshold {ram_thresh:.0f}%)")
        if disk.percent >= disk_thresh:
            alerts.append(f"Low disk space alert: {disk.percent:.1f}% used (threshold {disk_thresh:.0f}%)")

        if alerts or cpu >= 90 or memory.percent >= 90 or disk.percent >= 95:
            overall = "Attention needed - " + ("; ".join(alerts) if alerts else "one or more resources are heavily used.")
        elif cpu >= 75 or memory.percent >= 75 or disk.percent >= 85:
            overall = "Moderate load - keep an eye on resource usage."
        else:
            overall = "Normal - no high resource usage detected."

        try:
            self.kernel.memory.record_health(cpu, memory.percent, disk.percent, battery_pct)
        except Exception:
            pass
        if alerts:
            self.bus.publish(Events.HEALTH_ALERT, alerts)

        return {
            "cpu": cpu,
            "ram_percent": memory.percent,
            "ram_used_gb": memory.used / (1024 ** 3),
            "ram_total_gb": memory.total / (1024 ** 3),
            "disk_percent": disk.percent,
            "disk_used_gb": disk.used / (1024 ** 3),
            "disk_free_gb": disk.free / (1024 ** 3),
            "uptime": uptime,
            "battery_text": battery_text,
            "battery_percent": battery_pct,
            "temperature": temp_text,
            "top_processes": top_procs,
            "alerts": alerts,
            "overall": overall,
        }

    def get_pc_health(self) -> str:
        """Return a live summary of CPU, memory, disk, battery, temperature, top processes, alerts, and uptime."""
        try:
            m = self.get_health_metrics()
            lines = [
                "AETHER PC HEALTH REPORT",
                "-----------------------",
                f"CPU Usage       : {m['cpu']:.1f}%",
                f"RAM Usage       : {m['ram_percent']:.1f}% ({m['ram_used_gb']:.1f} GB / {m['ram_total_gb']:.1f} GB)",
                f"Disk Usage      : {m['disk_percent']:.1f}% ({m['disk_used_gb']:.1f} GB used / {m['disk_free_gb']:.1f} GB free)",
                f"System Uptime   : {m['uptime']}",
                f"Battery         : {m['battery_text']}",
                f"Temperature     : {m['temperature']}",
            ]
            if m["top_processes"]:
                lines.append("Top Processes   : " + ", ".join(
                    f"{p['name']} ({p['ram_pct']:.1f}% RAM)" for p in m["top_processes"][:3]
                ))
            if m["alerts"]:
                lines.append("Alerts          : " + " | ".join(m["alerts"]))
            lines.extend(["", f"Overall Status  : {m['overall']}"])
            return "\n".join(lines)
        except Exception as exc:
            log.exception("PC health check failed")
            return f"Could not collect PC health information: {exc}"

    def get_health_history(self, limit: int = 10) -> str:
        rows = self.kernel.memory.get_health_history(limit=limit)
        if not rows:
            return "No PC health history recorded yet."
        lines = [f"PC HEALTH HISTORY (last {len(rows)} snapshots):", "-----------------------------------------"]
        for r in rows:
            ts = r["timestamp"][:19].replace("T", " ")
            bat = f"{r['battery']:.0f}%" if r["battery"] is not None else "N/A"
            lines.append(f"  [{ts}] CPU: {r['cpu']:.1f}% | RAM: {r['ram']:.1f}% | Disk: {r['disk']:.1f}% | Bat: {bat}")
        return "\n".join(lines)

    def play_music(self, query: str) -> str:
        """Open YouTube search for a song."""
        if not query:
            return "What would you like to listen to?"
        encoded = requests.utils.quote(query)
        webbrowser.open(f"https://www.youtube.com/results?search_query={encoded}")
        return f"Searching YouTube for '{query}'."


# ─────────────────────────────────────────────
#  MODULE SELF-TEST
# ─────────────────────────────────────────────

if __name__ == "__main__":
    from core import AetherKernel
    kernel = AetherKernel()
    engine = ActionEngine(kernel)

    print("── Known folders ──")
    for k, v in known_folders().items():
        print(f"  {k:<10} {v}")

    print("\n── Directory Listing ──")
    print(engine.list_directory(str(Path.home())))

    print("\n── File Search ──")
    print(engine.find_file("README"))

    print("\n── Volume (status) ──")
    print(engine.set_volume())
