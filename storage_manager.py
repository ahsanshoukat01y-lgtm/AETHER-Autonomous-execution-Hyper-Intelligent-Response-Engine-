"""
AETHER - Autonomous Execution & Hyper-Intelligent Response Engine
storage_manager.py — Stage 13: Storage Manager
  • Disk usage analysis across drives/partitions
  • Large file discovery
  • Duplicate file detection (size + SHA-256)
  • Temporary file analysis & safe cleanup preview
  • User-approved safe deletion via Recycle Bin (send2trash)
"""

from __future__ import annotations

import hashlib
import os
import tempfile
from pathlib import Path
from typing import Any, Optional

import psutil

from core import AetherKernel, log
from permissions import PermissionsManager, get_permissions


def _fmt_bytes(num_bytes: int | float) -> str:
    val = float(num_bytes)
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if val < 1024.0:
            return f"{val:.1f} {unit}"
        val /= 1024.0
    return f"{val:.1f} PB"


def _sha256_file(path: Path, chunk_size: int = 65536) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        while True:
            chunk = fh.read(chunk_size)
            if not chunk:
                break
            h.update(chunk)
    return h.hexdigest()


class StorageManager:
    """Analyzes storage usage, large files, duplicates, and temp files safely."""

    def __init__(self, kernel: AetherKernel, permissions: Optional[PermissionsManager] = None):
        self.kernel = kernel
        self.cfg = kernel.config
        self.memory = kernel.memory
        self.permissions = permissions or get_permissions(kernel)   # shared policy state

    def analyze_disks(self) -> str:
        """Analyze disk usage across mounted partitions and generate warnings."""
        lines = ["AETHER STORAGE & DISK ANALYSIS", "------------------------------"]
        warnings: list[str] = []
        threshold = float(getattr(self.cfg, "health_disk_threshold", 90.0))

        seen_mounts: set[str] = set()
        for part in psutil.disk_partitions(all=False):
            if part.mountpoint in seen_mounts:
                continue
            seen_mounts.add(part.mountpoint)
            try:
                usage = psutil.disk_usage(part.mountpoint)
                lines.append(
                    f"  • {part.mountpoint:<6} {usage.percent:5.1f}% used | "
                    f"{_fmt_bytes(usage.used)} / {_fmt_bytes(usage.total)} "
                    f"({_fmt_bytes(usage.free)} free)"
                )
                if usage.percent >= threshold:
                    warnings.append(f"LOW DISK SPACE WARNING: {part.mountpoint} is {usage.percent:.1f}% full!")
            except OSError:
                continue

        if warnings:
            lines.append("")
            lines.extend(warnings)
        else:
            lines.append("\nStorage status: Healthy — no drives above warning threshold.")
        return "\n".join(lines)

    def find_large_files(self, folder: str = "", min_size_mb: float = 50.0, limit: int = 20) -> list[dict[str, Any]]:
        """Find files larger than `min_size_mb` inside `folder` (defaults to user home)."""
        root = Path(folder).expanduser() if folder else Path.home()
        if not root.exists():
            raise FileNotFoundError(f"Directory not found: {root}")
        min_bytes = int(max(0.01, min_size_mb) * 1024 * 1024)
        hits: list[dict[str, Any]] = []
        skip = {"$recycle.bin", "system volume information", "windows", "appdata", ".git", "node_modules"}

        for dirpath, dirnames, filenames in os.walk(str(root), topdown=True, onerror=lambda e: None):
            dirnames[:] = [d for d in dirnames if d.lower() not in skip]
            for fn in filenames:
                fp = Path(dirpath) / fn
                try:
                    sz = fp.stat().st_size
                    if sz >= min_bytes:
                        hits.append({"path": str(fp), "size": sz, "size_human": _fmt_bytes(sz)})
                except OSError:
                    continue

        hits.sort(key=lambda x: -x["size"])
        return hits[:limit]

    def format_large_files(self, folder: str = "", min_size_mb: float = 50.0) -> str:
        hits = self.find_large_files(folder, min_size_mb=min_size_mb)
        if not hits:
            return f"No files >= {min_size_mb:g} MB found in '{folder or Path.home()}'."
        lines = [f"LARGE FILES (>= {min_size_mb:g} MB):", "---------------------------"]
        for h in hits:
            lines.append(f"  • {h['size_human']:>10}  {h['path']}")
        return "\n".join(lines)

    def find_duplicates(self, folder: str, min_size_bytes: int = 1, max_files: int = 5000) -> list[list[str]]:
        """Detect exact duplicate files inside `folder` using size grouping + SHA-256."""
        root = Path(folder).expanduser()
        if not root.exists() or not root.is_dir():
            raise FileNotFoundError(f"Directory not found: {folder}")

        by_size: dict[int, list[Path]] = {}
        scanned = 0
        for dirpath, _, filenames in os.walk(str(root), onerror=lambda e: None):
            for fn in filenames:
                fp = Path(dirpath) / fn
                try:
                    sz = fp.stat().st_size
                    if sz >= min_size_bytes:
                        by_size.setdefault(sz, []).append(fp)
                        scanned += 1
                        if scanned >= max_files:
                            break
                except OSError:
                    continue
            if scanned >= max_files:
                break

        groups: list[list[str]] = []
        for sz, paths in by_size.items():
            if len(paths) < 2:
                continue
            by_hash: dict[str, list[str]] = {}
            for p in paths:
                try:
                    digest = _sha256_file(p)
                    by_hash.setdefault(digest, []).append(str(p))
                except OSError:
                    continue
            for dup_list in by_hash.values():
                if len(dup_list) >= 2:
                    groups.append(dup_list)
        return groups

    def format_duplicates(self, folder: str) -> str:
        groups = self.find_duplicates(folder)
        if not groups:
            return f"No duplicate files found in '{folder}'."
        lines = [f"DUPLICATE FILE GROUPS ({len(groups)}):", "---------------------------------"]
        for idx, grp in enumerate(groups[:15], 1):
            try:
                sz = _fmt_bytes(Path(grp[0]).stat().st_size)
            except OSError:
                sz = "?"
            lines.append(f"Group {idx} ({sz} each):")
            for p in grp:
                lines.append(f"    • {p}")
        return "\n".join(lines)

    def analyze_temp_files(self, temp_dir: Optional[str] = None, limit: int = 30) -> dict[str, Any]:
        """Analyze temporary files and compute safely reclaimable space (read-only preview)."""
        root = Path(temp_dir) if temp_dir else Path(tempfile.gettempdir())
        if not root.exists():
            return {"temp_dir": str(root), "count": 0, "total_bytes": 0, "files": []}

        files: list[dict[str, Any]] = []
        total_bytes = 0
        for item in root.iterdir():
            try:
                if item.is_file():
                    sz = item.stat().st_size
                    total_bytes += sz
                    files.append({"path": str(item), "size": sz, "size_human": _fmt_bytes(sz)})
            except OSError:
                continue

        files.sort(key=lambda x: -x["size"])
        return {
            "temp_dir": str(root),
            "count": len(files),
            "total_bytes": total_bytes,
            "total_human": _fmt_bytes(total_bytes),
            "files": files[:limit],
            "all_paths": [f["path"] for f in files],
        }

    def preview_cleanup(self, temp_dir: Optional[str] = None) -> str:
        info = self.analyze_temp_files(temp_dir=temp_dir)
        lines = [
            "TEMP STORAGE CLEANUP PREVIEW (NO FILES DELETED)",
            "----------------------------------------------",
            f"Temp Directory : {info['temp_dir']}",
            f"Candidate Files: {info['count']}",
            f"Reclaimable    : {info.get('total_human', '0 B')}",
        ]
        for f in info["files"][:10]:
            lines.append(f"  • {f['size_human']:>10}  {Path(f['path']).name}")
        lines.append("\nConfirm cleanup explicitly before deleting any temporary files.")
        return "\n".join(lines)

    def execute_cleanup(self, paths: list[str], approved: bool = False) -> str:
        """Delete approved temporary files via Recycle Bin (never silently)."""
        if not approved:
            return "Cleanup aborted: explicit user approval is required before deleting files."
        try:
            import send2trash
        except ImportError:
            return "Safe cleanup requires 'send2trash' (pip install send2trash)."

        removed = 0
        skipped = 0
        for p_str in paths:
            if self.permissions.is_protected_path(p_str):
                skipped += 1
                continue
            p = Path(p_str)
            if p.exists() and p.is_file():
                try:
                    send2trash.send2trash(str(p))
                    removed += 1
                except Exception:
                    skipped += 1
        self.memory.log_audit("storage", "cleanup", f"removed={removed}", "ok", f"skipped={skipped}")
        return f"Safe cleanup complete: moved {removed} file(s) to Recycle Bin (skipped {skipped})."
