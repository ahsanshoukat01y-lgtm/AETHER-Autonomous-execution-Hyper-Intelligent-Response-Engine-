"""
AETHER - Autonomous Execution & Hyper-Intelligent Response Engine
backup_manager.py — Stage 10: Backup & Restore Manager
  • Manual & scheduled versioned backups of selected folders
  • SHA-256 manifest verification
  • Restore preview (conflicts vs clean restores)
  • Confirmation-gated restore (never overwrites existing files without approval)
  • Automated recovery testing into an isolated temp directory
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import tempfile
import threading
from datetime import datetime
from pathlib import Path
from typing import Any, Optional

from core import DATA_DIR, AetherKernel, Events, log
from permissions import PermissionsManager, get_permissions

DEFAULT_BACKUP_VAULT = DATA_DIR / "backups_vault"
RECOVERY_DIRNAME = "_recovery"          # inside the vault; holds originals saved before an overwrite-restore
_WIN_DRIVE = re.compile(r"^[A-Za-z]:")


class BackupSecurityError(ValueError):
    """A manifest entry or destination would escape its allowed directory."""


def _safe_relative(rel: Any) -> str:
    """Validate a manifest-relative path and return it normalised with '/' separators."""
    if not isinstance(rel, str) or not rel.strip() or "\x00" in rel:
        raise BackupSecurityError("empty or invalid path in manifest")
    norm = rel.replace("\\", "/")
    if norm.startswith("/") or _WIN_DRIVE.match(norm):
        raise BackupSecurityError(f"absolute path not allowed in manifest: {rel!r}")
    parts = [p for p in norm.split("/") if p not in ("", ".")]
    if not parts or ".." in parts:
        raise BackupSecurityError(f"unsafe path in manifest: {rel!r}")
    return "/".join(parts)


def _is_inside(child: str | Path, parent: str | Path) -> bool:
    """True if `child` resolves to `parent` or somewhere inside it (symlinks/junctions resolved)."""
    c = os.path.normcase(os.path.realpath(str(child)))
    p = os.path.normcase(os.path.realpath(str(parent))).rstrip("\\/")
    return c == p or c.startswith(p + os.sep)


def _resolve_inside(base: Path, rel: str) -> Path:
    """base / rel, guaranteed to stay inside base. Raises BackupSecurityError otherwise."""
    dst = Path(base) / _safe_relative(rel)
    if not _is_inside(dst, base):
        raise BackupSecurityError(f"path escapes its destination folder: {rel!r}")
    return dst


def _sha256(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        while True:
            chunk = fh.read(65536)
            if not chunk:
                break
            h.update(chunk)
    return h.hexdigest()


class BackupManager:
    """Versioned, checksum-verified backup and restore engine."""

    def __init__(
        self,
        kernel: AetherKernel,
        vault_dir: Optional[Path] = None,
        permissions: Optional[PermissionsManager] = None,
    ):
        self.kernel = kernel
        self.cfg = kernel.config
        self.bus = kernel.bus
        self.memory = kernel.memory
        self.permissions = permissions or get_permissions(kernel)     # one shared policy state
        cfg_dir = getattr(self.cfg, "backup_target_dir", "") or ""
        self.vault_dir = Path(vault_dir) if vault_dir else (Path(cfg_dir) if cfg_dir else DEFAULT_BACKUP_VAULT)
        self.vault_dir.mkdir(parents=True, exist_ok=True)
        self._sched_timer: Optional[threading.Timer] = None
        self._sched_stop = threading.Event()

    def create_backup(self, source_dirs: list[str], label: str = "manual") -> dict[str, Any]:
        """Create a versioned backup snapshot with SHA-256 manifest."""
        if not source_dirs:
            raise ValueError("At least one source folder must be specified for backup.")

        clean_sources: list[Path] = []
        for s in source_dirs:
            p = Path(s).expanduser().resolve()
            if not p.exists():
                raise FileNotFoundError(f"Backup source not found: {s}")
            clean_sources.append(p)

        stamp = datetime.now().strftime("%Y%m%d_%H%M%S_%f")[:20]
        safe_label = "".join(c if c.isalnum() or c in "-_" else "_" for c in (label or "manual"))
        backup_id = f"{stamp}_{safe_label}"
        dest_root = self.vault_dir / backup_id
        if dest_root.exists():                       # never merge into an existing backup
            backup_id = f"{backup_id}_{os.getpid()}"
            dest_root = self.vault_dir / backup_id
        files_root = dest_root / "files"
        files_root.mkdir(parents=True, exist_ok=True)

        manifest_files: list[dict[str, Any]] = []
        total_bytes = 0

        for idx, src_root in enumerate(clean_sources):
            root_tag = f"src_{idx}_{src_root.name or 'root'}"
            if src_root.is_file():
                rel = src_root.name
                dst = files_root / root_tag / rel
                dst.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(src_root, dst)
                sz = dst.stat().st_size
                total_bytes += sz
                manifest_files.append({
                    "source_root": str(src_root.parent),
                    "rel_path": rel,
                    "archive_rel": f"{root_tag}/{rel}",
                    "size": sz,
                    "sha256": _sha256(dst),
                })
                continue

            for dirpath, dirnames, filenames in os.walk(str(src_root), onerror=lambda e: None):
                # never descend into the vault itself (would back up backups recursively)
                dirnames[:] = [d for d in dirnames if not _is_inside(Path(dirpath) / d, self.vault_dir)]
                for fn in filenames:
                    src_file = Path(dirpath) / fn
                    rel = str(src_file.relative_to(src_root))
                    dst = files_root / root_tag / rel
                    dst.parent.mkdir(parents=True, exist_ok=True)
                    try:
                        shutil.copy2(src_file, dst)
                        sz = dst.stat().st_size
                        total_bytes += sz
                        manifest_files.append({
                            "source_root": str(src_root),
                            "rel_path": rel.replace("\\", "/"),
                            "archive_rel": f"{root_tag}/{rel}".replace("\\", "/"),
                            "size": sz,
                            "sha256": _sha256(dst),
                        })
                    except OSError as exc:
                        log.warning(f"Backup skipped '{src_file}': {exc}")

        manifest = {
            "backup_id": backup_id,
            "created_at": datetime.now().isoformat(),
            "label": safe_label,
            "sources": [str(s) for s in clean_sources],
            "file_count": len(manifest_files),
            "total_bytes": total_bytes,
            "files": manifest_files,
        }
        (dest_root / "manifest.json").write_text(json.dumps(manifest, indent=2), encoding="utf-8")
        self.memory.log_audit("backup", "create", backup_id, "ok", f"{len(manifest_files)} files")
        self.bus.publish(Events.BACKUP_COMPLETE, {"backup_id": backup_id, "files": len(manifest_files)})
        return manifest

    def list_backups(self) -> list[dict[str, Any]]:
        backups: list[dict[str, Any]] = []
        if not self.vault_dir.exists():
            return backups
        for entry in sorted(self.vault_dir.iterdir(), reverse=True):
            mf = entry / "manifest.json"
            if mf.is_file():
                try:
                    data = json.loads(mf.read_text(encoding="utf-8"))
                    backups.append({
                        "backup_id": data.get("backup_id", entry.name),
                        "created_at": data.get("created_at", ""),
                        "label": data.get("label", ""),
                        "file_count": data.get("file_count", 0),
                        "total_bytes": data.get("total_bytes", 0),
                        "sources": data.get("sources", []),
                    })
                except Exception:
                    continue
        return backups

    def _load_manifest(self, backup_id: str) -> tuple[Path, dict[str, Any]]:
        bdir = self.vault_dir / backup_id
        mf = bdir / "manifest.json"
        if not mf.is_file():
            raise FileNotFoundError(f"Backup '{backup_id}' not found.")
        return bdir, json.loads(mf.read_text(encoding="utf-8"))

    def verify_backup(self, backup_id: str) -> dict[str, Any]:
        """Verify every archived file against its stored SHA-256 checksum."""
        bdir, manifest = self._load_manifest(backup_id)
        files_root = bdir / "files"
        ok_count = 0
        mismatches: list[str] = []
        missing: list[str] = []

        for item in manifest.get("files", []):
            archived = files_root / item["archive_rel"]
            if not archived.is_file():
                missing.append(item["archive_rel"])
                continue
            if _sha256(archived) != item["sha256"]:
                mismatches.append(item["archive_rel"])
            else:
                ok_count += 1

        valid = not mismatches and not missing
        self.memory.log_audit("backup", "verify", backup_id, "ok" if valid else "failed",
                              f"verified={ok_count}, missing={len(missing)}, corrupt={len(mismatches)}")
        return {
            "backup_id": backup_id,
            "valid": valid,
            "verified_files": ok_count,
            "missing_files": missing,
            "corrupted_files": mismatches,
        }

    # ── Restore: choosing, planning, executing ─────────────────

    def resolve_backup(self, ref: str) -> str:
        """Turn '1' (1 = newest), 'latest', a full id or a unique fragment into a backup_id."""
        backups = self.list_backups()                      # newest first
        if not backups:
            raise ValueError("No backups found in the vault.")
        r = (ref or "").strip().lower()
        if r in ("", "latest", "last", "newest", "recent", "most recent"):
            return backups[0]["backup_id"]
        m = re.fullmatch(r"(?:no\.?|number|backup)?\s*#?\s*(\d{1,3})", r)
        if m:
            idx = int(m.group(1))
            if 1 <= idx <= len(backups):
                return backups[idx - 1]["backup_id"]
            raise ValueError(f"There is no backup number {idx}; I only have {len(backups)}.")
        exact = [b for b in backups if b["backup_id"].lower() == r]
        if exact:
            return exact[0]["backup_id"]
        part = [b for b in backups if r in b["backup_id"].lower()]
        if len(part) == 1:
            return part[0]["backup_id"]
        if len(part) > 1:
            raise ValueError(f"'{ref}' matches {len(part)} backups; please be more specific.")
        raise ValueError(f"No backup matches '{ref}'.")

    def format_backup_list(self, limit: int = 15) -> str:
        items = self.list_backups()
        if not items:
            return "No backups found in the vault yet."
        lines = [f"SAVED BACKUPS ({len(items)}), newest first:"]
        for i, b in enumerate(items[:limit], 1):
            lines.append(f"  {i}. {b['backup_id']} | {b['file_count']} files | {b['created_at'][:19]}")
        return "\n".join(lines)

    def _manifest_problems(self, backup_id: str, manifest: dict[str, Any]) -> list[str]:
        """Structural/security checks on a manifest before any file is touched."""
        problems: list[str] = []
        if manifest.get("backup_id") not in (None, backup_id):
            problems.append("manifest backup_id does not match its folder")
        sources = [str(x) for x in manifest.get("sources", [])]
        allowed_roots = {os.path.normcase(os.path.abspath(x)) for x in sources}
        allowed_roots |= {os.path.normcase(os.path.abspath(os.path.dirname(x))) for x in sources}
        for item in manifest.get("files", []):
            try:
                if not all(k in item for k in ("rel_path", "archive_rel", "sha256", "source_root")):
                    raise BackupSecurityError("manifest entry is missing required fields")
                _safe_relative(item["rel_path"])
                _safe_relative(item["archive_rel"])
                if os.path.normcase(os.path.abspath(str(item["source_root"]))) not in allowed_roots:
                    raise BackupSecurityError(f"source_root {item['source_root']!r} is not a recorded backup source")
            except BackupSecurityError as exc:
                problems.append(str(exc))
        return problems[:5]

    def _dest_path(self, manifest: dict[str, Any], item: dict[str, Any], target_dir: Optional[str]) -> Path:
        """Where `item` would be restored. Always inside its base folder (raises BackupSecurityError)."""
        if target_dir:
            base = Path(target_dir).expanduser()
            multi = len(manifest.get("sources", [])) > 1
            return _resolve_inside(base, item["archive_rel"] if multi else item["rel_path"])
        return _resolve_inside(Path(item["source_root"]), item["rel_path"])

    def preview_restore(self, backup_id: str, target_dir: Optional[str] = None) -> dict[str, Any]:
        """Preview what restoring `backup_id` would write or overwrite without changing files."""
        _, manifest = self._load_manifest(backup_id)
        new_files: list[str] = []
        conflicts: list[str] = []
        for item in manifest.get("files", []):
            try:
                dst = self._dest_path(manifest, item, target_dir)
            except BackupSecurityError:
                continue
            (conflicts if dst.exists() else new_files).append(str(dst))
        return {
            "backup_id": backup_id,
            "total_files": len(manifest.get("files", [])),
            "new_files": new_files,
            "conflicts": conflicts,
        }

    def prepare_restore(self, backup_id: str, target_dir: Optional[str] = None, verify: bool = True) -> dict[str, Any]:
        """
        Read-only restore plan. Checks permission policy, manifest safety and (optionally) SHA-256
        integrity, then classifies every file as new / identical / conflict / blocked.
        Nothing on disk is changed.
        """
        bdir, manifest = self._load_manifest(backup_id)
        plan: dict[str, Any] = {
            "backup_id": backup_id, "ok": False, "reason": "", "target_dir": target_dir or "",
            "total_files": len(manifest.get("files", [])), "integrity": None,
            "new": [], "identical": [], "conflicts": [], "blocked": [], "_entries": [],
        }
        decision = self.permissions.check("backup_restore", backup_id)
        if not decision.allowed:
            plan["reason"] = f"Restore is blocked by your permission policy: {decision.reason}"
            return plan
        problems = self._manifest_problems(backup_id, manifest)
        if problems:
            plan["reason"] = "Backup manifest failed safety checks: " + "; ".join(problems)
            return plan
        if verify:
            ver = self.verify_backup(backup_id)
            plan["integrity"] = ver
            if not ver["valid"]:
                plan["reason"] = (f"Integrity check FAILED ({len(ver['corrupted_files'])} corrupt, "
                                  f"{len(ver['missing_files'])} missing file(s)). Restore refused.")
                return plan

        for item in manifest.get("files", []):
            try:
                dst = self._dest_path(manifest, item, target_dir)
            except BackupSecurityError as exc:
                plan["blocked"].append((item.get("rel_path", "?"), str(exc)))
                continue
            if self.permissions.is_protected_path(dst):
                plan["blocked"].append((str(dst), "protected system folder"))
            elif dst.is_dir():
                plan["blocked"].append((str(dst), "a folder exists where this file belongs"))
            elif dst.exists():
                try:
                    same = _sha256(dst) == item["sha256"]
                except OSError:
                    same = False
                plan["identical" if same else "conflicts"].append(str(dst))
                plan["_entries"].append((item, dst, "identical" if same else "conflict"))
            else:
                plan["new"].append(str(dst))
                plan["_entries"].append((item, dst, "new"))
        plan["ok"] = True
        return plan

    @staticmethod
    def format_restore_plan(plan: dict[str, Any], sample: int = 6) -> str:
        """Human-readable summary of `prepare_restore()` output."""
        if not plan.get("ok"):
            return plan.get("reason") or "Restore cannot proceed."
        def _names(paths: list[str]) -> str:
            shown = [f"      - {p}" for p in paths[:sample]]
            if len(paths) > sample:
                shown.append(f"      … and {len(paths) - sample} more")
            return "\n".join(shown)
        where = plan["target_dir"] or "their original locations"
        lines = [f"Integrity check PASSED for '{plan['backup_id']}' ({plan['total_files']} file(s), SHA-256).",
                 f"Restore plan → {where}:"]
        if plan["new"]:
            lines += [f"  • {len(plan['new'])} NEW file(s) will be created:", _names(plan["new"])]
        if plan["conflicts"]:
            lines += [f"  • {len(plan['conflicts'])} file(s) already exist and DIFFER (kept unless you say 'overwrite'):",
                      _names(plan["conflicts"])]
        if plan["identical"]:
            lines.append(f"  • {len(plan['identical'])} file(s) already identical (nothing to do)")
        if plan["blocked"]:
            lines.append(f"  • {len(plan['blocked'])} file(s) BLOCKED (protected or unsafe): "
                         + "; ".join(f"{a} ({b})" for a, b in plan["blocked"][:3]))
        return "\n".join(lines)

    def restore_backup_detailed(
        self,
        backup_id: str,
        target_dir: Optional[str] = None,
        overwrite: bool = False,
        approved: bool = False,
        verify: bool = True,
    ) -> dict[str, Any]:
        """
        Perform a restore. Needs approved=True. Re-verifies integrity and re-plans at execution time.
        Existing files are only replaced when overwrite=True, and every replaced file is first
        copied to <vault>/_recovery/. Each restored file is written to a temp name, hash-checked,
        then moved into place. Returns a dict with exact counts; ok is True only if nothing failed.
        """
        res: dict[str, Any] = {"backup_id": backup_id, "ok": False, "refused": False, "restored": 0,
                               "overwritten": 0, "skipped_existing": 0, "skipped_identical": 0,
                               "blocked": 0, "failed": [], "recovery_dir": "", "message": ""}
        if not approved:
            res.update(refused=True, message="Restore requires explicit user confirmation. Preview first and confirm to proceed.")
            return res
        plan = self.prepare_restore(backup_id, target_dir, verify=verify)
        if not plan["ok"]:
            res.update(refused=True, message=plan["reason"])
            self.memory.log_audit("backup", "restore", backup_id, "refused", plan["reason"][:200])
            return res

        bdir, manifest = self._load_manifest(backup_id)
        files_root = bdir / "files"
        res["blocked"] = len(plan["blocked"])
        rec_dir: Optional[Path] = None
        rec_index: list[dict[str, str]] = []

        for n, (item, dst, kind) in enumerate(plan["_entries"]):
            if kind == "identical":
                res["skipped_identical"] += 1
                continue
            if kind == "conflict" and not overwrite:
                res["skipped_existing"] += 1
                continue
            tmp = dst.with_name(dst.name + ".aether_restore_tmp")
            try:
                src = files_root / _safe_relative(item["archive_rel"])
                if not src.is_file():
                    raise FileNotFoundError("archived copy missing")
                if kind == "conflict":                       # keep the user's current file first
                    if rec_dir is None:
                        rec_dir = self.vault_dir / RECOVERY_DIRNAME / f"{datetime.now():%Y%m%d_%H%M%S}_{backup_id}"
                        (rec_dir / "files").mkdir(parents=True, exist_ok=True)
                    saved = rec_dir / "files" / f"{n}_{dst.name}"
                    shutil.copy2(dst, saved)
                    rec_index.append({"original_path": str(dst), "saved_copy": str(saved), "sha256": _sha256(saved)})
                dst.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(src, tmp)
                if _sha256(tmp) != item["sha256"]:
                    raise OSError("checksum mismatch after copy")
                os.replace(tmp, dst)
                res["overwritten" if kind == "conflict" else "restored"] += 1
            except (OSError, BackupSecurityError) as exc:
                res["failed"].append(f"{dst}: {exc}")
                try:
                    if tmp.exists():
                        tmp.unlink()
                except OSError:
                    pass

        if rec_dir is not None:
            (rec_dir / "recovery.json").write_text(
                json.dumps({"backup_id": backup_id, "created_at": datetime.now().isoformat(), "files": rec_index}, indent=2),
                encoding="utf-8")
            res["recovery_dir"] = str(rec_dir)

        res["ok"] = not res["failed"]
        done = res["restored"] + res["overwritten"]
        if res["ok"]:
            head = f"Restore complete for '{backup_id}':"
        else:
            head = f"Restore finished WITH ERRORS for '{backup_id}':"
        parts = [f"restored {res['restored']} new file(s)"]
        if res["overwritten"]:
            parts.append(f"replaced {res['overwritten']} existing file(s) (originals saved in {res['recovery_dir']})")
        parts.append(f"skipped {res['skipped_existing']} existing file(s)")
        if res["skipped_identical"]:
            parts.append(f"{res['skipped_identical']} already identical")
        if res["blocked"]:
            parts.append(f"{res['blocked']} blocked (protected/unsafe)")
        if res["failed"]:
            parts.append(f"{len(res['failed'])} FAILED (first: {res['failed'][0]})")
        res["message"] = f"{head} " + ", ".join(parts) + "."
        self.memory.log_audit("backup", "restore", backup_id, "ok" if res["ok"] else "partial",
                              f"restored={res['restored']}, overwritten={res['overwritten']}, "
                              f"skipped_existing={res['skipped_existing']}, failed={len(res['failed'])}, done={done}")
        return res

    def restore_backup(
        self,
        backup_id: str,
        target_dir: Optional[str] = None,
        overwrite: bool = False,
        approved: bool = False,
    ) -> str:
        """Restore files from backup. Requires `approved=True`; never overwrites unless `overwrite=True`."""
        return self.restore_backup_detailed(backup_id, target_dir, overwrite, approved)["message"]

    def test_recovery(self, backup_id: str) -> dict[str, Any]:
        """Verify backup by performing a sandboxed restore to a temp directory and checking hashes."""
        verify_res = self.verify_backup(backup_id)
        if not verify_res["valid"]:
            return {"backup_id": backup_id, "passed": False, "reason": "Archive checksum verification failed", **verify_res}

        _, manifest = self._load_manifest(backup_id)
        with tempfile.TemporaryDirectory(prefix="aether_recovery_test_") as tmp:
            res = self.restore_backup_detailed(backup_id, target_dir=tmp, overwrite=True, approved=True, verify=False)
            if not res["ok"]:
                return {"backup_id": backup_id, "passed": False, "reason": res["message"]}
            checked = 0
            for item in manifest.get("files", []):
                restored_file = self._dest_path(manifest, item, tmp)
                if not restored_file.is_file() or _sha256(restored_file) != item["sha256"]:
                    return {"backup_id": backup_id, "passed": False, "reason": f"Hash mismatch on {item['rel_path']}"}
                checked += 1
        self.memory.log_audit("backup", "recovery_test", backup_id, "ok", f"checked={checked}")
        return {"backup_id": backup_id, "passed": True, "files_recovered": checked}

    # ── Scheduled Backup ──────────────────────

    def schedule_backup(self, source_dirs: list[str], interval_minutes: float = 60.0) -> str:
        self.stop_scheduled_backup()
        self._sched_stop.clear()
        interval_sec = max(10.0, float(interval_minutes) * 60.0)

        def _tick():
            if self._sched_stop.is_set():
                return
            try:
                self.create_backup(source_dirs, label="scheduled")
            except Exception as exc:
                log.warning(f"Scheduled backup failed: {exc}")
            if not self._sched_stop.is_set():
                self._sched_timer = threading.Timer(interval_sec, _tick)
                self._sched_timer.daemon = True
                self._sched_timer.start()

        self._sched_timer = threading.Timer(interval_sec, _tick)
        self._sched_timer.daemon = True
        self._sched_timer.start()
        self.memory.log_audit("backup", "schedule", ",".join(source_dirs), "ok", f"interval_min={interval_minutes}")
        return f"Scheduled backups every {interval_minutes:g} minute(s) for {len(source_dirs)} folder(s)."

    def stop_scheduled_backup(self) -> str:
        self._sched_stop.set()
        if self._sched_timer is not None:
            self._sched_timer.cancel()
            self._sched_timer = None
        return "Scheduled backups stopped."
