"""
AETHER - Autonomous Execution & Hyper-Intelligent Response Engine
coding_assistant.py — Stage 11: AI Coding Assistant
  • AST-based Python code explanation & static improvement suggestions
  • Stack trace / error analysis
  • Project structure understanding
  • Change preview (unified diff) + user-approved file edits + rollback
  • Safe test runner (never executes untrusted generated code automatically)
"""

from __future__ import annotations

import ast
import difflib
import os
import re
import shutil
import subprocess
import sys
import uuid
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any, Optional

from core import BASE_DIR, DATA_DIR, AetherKernel, log
from permissions import PermissionsManager, get_permissions

ROLLBACK_DIR = DATA_DIR / "code_rollbacks"


@dataclass
class PendingCodeChange:
    proposal_id: str
    file_path: str
    old_content: str
    new_content: str
    diff: str
    backup_path: str = ""
    applied: bool = False


class CodingAssistant:
    """Safe code analysis, diff-previewed editing, rollback, and test helper."""

    def __init__(self, kernel: AetherKernel, permissions: Optional[PermissionsManager] = None):
        self.kernel = kernel
        self.memory = kernel.memory
        self.permissions = permissions or get_permissions(kernel)   # shared policy state
        self.rollback_dir = ROLLBACK_DIR
        self.rollback_dir.mkdir(parents=True, exist_ok=True)
        self._proposals: dict[str, PendingCodeChange] = {}

    # ── Project Understanding ─────────────────

    def analyze_project(self, root_dir: Optional[str] = None) -> str:
        root = Path(root_dir).expanduser().resolve() if root_dir else BASE_DIR
        if not root.exists():
            raise FileNotFoundError(f"Project directory not found: {root}")

        py_files = sorted(
            p for p in root.glob("*.py")
            if "_before_" not in p.name and not p.name.startswith("patch_")
        )
        total_lines = 0
        total_classes = 0
        total_funcs = 0
        module_summaries: list[str] = []

        for fp in py_files[:30]:
            try:
                src = fp.read_text(encoding="utf-8", errors="ignore")
                lines = len(src.splitlines())
                total_lines += lines
                tree = ast.parse(src)
                classes = [n.name for n in tree.body if isinstance(n, ast.ClassDef)]
                funcs = [n.name for n in tree.body if isinstance(n, ast.FunctionDef)]
                total_classes += len(classes)
                total_funcs += len(funcs)
                module_summaries.append(
                    f"  • {fp.name:<24} {lines:4d} lines | classes={len(classes)} funcs={len(funcs)}"
                )
            except Exception as exc:
                module_summaries.append(f"  • {fp.name:<24} (parse warning: {exc})")

        lines_out = [
            f"PROJECT ANALYSIS: {root}",
            "-" * 50,
            f"Active Python Modules : {len(py_files)}",
            f"Total Lines / Classes / Top-level Funcs : {total_lines} / {total_classes} / {total_funcs}",
            "",
            *module_summaries,
        ]
        return "\n".join(lines_out)

    # ── Code Explanation & Static Review ──────

    def explain_file(self, path_or_name: str) -> str:
        target = self._resolve_code_path(path_or_name)
        src = target.read_text(encoding="utf-8", errors="replace")
        try:
            tree = ast.parse(src)
        except SyntaxError as exc:
            return f"Syntax error in '{target.name}' at line {exc.lineno}: {exc.msg}"

        doc = ast.get_docstring(tree) or "(no module docstring)"
        imports: list[str] = []
        classes: list[str] = []
        funcs: list[str] = []
        for node in tree.body:
            if isinstance(node, ast.Import):
                imports.extend(alias.name for alias in node.names)
            elif isinstance(node, ast.ImportFrom) and node.module:
                imports.append(node.module)
            elif isinstance(node, ast.ClassDef):
                methods = [m.name for m in node.body if isinstance(m, ast.FunctionDef)]
                classes.append(f"{node.name} ({len(methods)} methods)")
            elif isinstance(node, ast.FunctionDef):
                funcs.append(node.name)

        lines = [
            f"CODE EXPLANATION: {target.name}",
            "-" * 40,
            f"Summary   : {doc.splitlines()[0]}",
            f"Lines     : {len(src.splitlines())}",
            f"Imports   : {', '.join(imports[:15]) or 'none'}",
            f"Classes   : {', '.join(classes) or 'none'}",
            f"Functions : {', '.join(funcs[:15]) or 'none'}",
        ]
        return "\n".join(lines)

    def review_code(self, path_or_code: str) -> str:
        """Perform safe static AST analysis and suggest code improvements."""
        p = Path(path_or_code)
        if p.exists() and p.is_file():
            src = p.read_text(encoding="utf-8", errors="replace")
            label = p.name
        else:
            cand = BASE_DIR / path_or_code
            if cand.is_file():
                src = cand.read_text(encoding="utf-8", errors="replace")
                label = cand.name
            else:
                src = path_or_code
                label = "snippet"

        issues: list[str] = []
        try:
            tree = ast.parse(src)
        except SyntaxError as exc:
            return f"SyntaxError in {label} at line {exc.lineno}, col {exc.offset}: {exc.msg}"

        for node in ast.walk(tree):
            if isinstance(node, ast.ExceptHandler) and node.type is None:
                issues.append(f"Line {node.lineno}: Bare 'except:' catches SystemExit/KeyboardInterrupt — catch 'Exception' instead.")
            elif isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id in ("eval", "exec"):
                issues.append(f"Line {node.lineno}: Avoid dynamic '{node.func.id}()' on untrusted input.")
            elif isinstance(node, ast.FunctionDef):
                if not ast.get_docstring(node) and not node.name.startswith("_"):
                    issues.append(f"Line {node.lineno}: Public function '{node.name}' lacks a docstring.")
                body_len = (getattr(node, "end_lineno", node.lineno) - node.lineno)
                if body_len > 60:
                    issues.append(f"Line {node.lineno}: Function '{node.name}' is {body_len} lines long — consider splitting.")

        if not issues:
            return f"Code review for '{label}': Clean syntax and no obvious static issues detected."
        return f"CODE REVIEW SUGGESTIONS ({label}):\n" + "\n".join(f"  • {i}" for i in issues[:15])

    # ── Error & Stack Trace Analysis ──────────

    @staticmethod
    def analyze_error(trace_text: str) -> str:
        """Analyze a Python error or stack trace and provide actionable debugging advice."""
        text = (trace_text or "").strip()
        if not text:
            return "Provide an error message or stack trace to analyze."

        locs = re.findall(r'File "([^"]+)", line (\d+), in (\S+)', text)
        exc_match = re.search(r"([A-Za-z_][A-Za-z0-9_]*(?:Error|Exception))\s*:\s*(.+)$", text, re.MULTILINE)
        exc_type = exc_match.group(1) if exc_match else "UnknownError"
        exc_msg = exc_match.group(2).strip() if exc_match else text.splitlines()[-1]

        hints = {
            "ModuleNotFoundError": "Install the missing package into the active Python environment or verify PYTHONPATH.",
            "ImportError": "Check circular imports or verify the symbol name exported by the target module.",
            "FileNotFoundError": "Verify the path exists and check relative vs absolute working directory.",
            "PermissionError": "Ensure the file is not locked by another process and is outside protected system directories.",
            "KeyError": "Use dict.get(key, default) or validate the dictionary schema before indexing.",
            "AttributeError": "Check whether the object is None or an unexpected type before accessing the attribute.",
            "TypeError": "Verify argument count/types passed to the function call.",
            "SyntaxError": "Check missing colons, unclosed brackets/quotes, or invalid indentation near the reported line.",
        }
        advice = hints.get(exc_type, "Inspect the last frame variables and add explicit input validation.")

        lines = [
            "STACK TRACE / ERROR ANALYSIS",
            "----------------------------",
            f"Exception : {exc_type}",
            f"Message   : {exc_msg}",
        ]
        if locs:
            last_file, last_line, last_fn = locs[-1]
            lines.append(f"Origin    : {last_file}:{last_line} in {last_fn}()")
        lines.append(f"Guidance  : {advice}")
        return "\n".join(lines)

    # ── Safe Change Preview, Apply & Rollback ─

    def propose_change(self, file_path: str, new_content: str) -> PendingCodeChange:
        """Create a unified-diff preview without modifying disk."""
        target = self._resolve_code_path(file_path, must_exist=False)
        dec = self.permissions.check("code_modify", str(target), destructive=True)
        if not dec.allowed:
            raise PermissionError(dec.reason)

        old_content = target.read_text(encoding="utf-8", errors="replace") if target.exists() else ""
        diff_lines = list(difflib.unified_diff(
            old_content.splitlines(keepends=True),
            new_content.splitlines(keepends=True),
            fromfile=f"a/{target.name}",
            tofile=f"b/{target.name}",
        ))
        diff_str = "".join(diff_lines) or "(no textual differences)"
        pid = uuid.uuid4().hex[:8]
        prop = PendingCodeChange(
            proposal_id=pid,
            file_path=str(target),
            old_content=old_content,
            new_content=new_content,
            diff=diff_str,
        )
        self._proposals[pid] = prop
        return prop

    def apply_change(self, proposal_id: str, approved: bool = False) -> str:
        """Apply a proposed code change ONLY when explicitly approved by the user."""
        if not approved:
            return "Code modification cancelled: explicit user approval is required."
        prop = self._proposals.get(proposal_id)
        if not prop:
            raise KeyError(f"Code change proposal '{proposal_id}' not found.")

        target = Path(prop.file_path)
        dec = self.permissions.check("code_modify", str(target), destructive=True)
        if not dec.allowed:
            return dec.reason

        if target.exists():
            stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
            bak = self.rollback_dir / f"{target.name}.{stamp}.{proposal_id}.bak"
            shutil.copy2(target, bak)
            prop.backup_path = str(bak)

        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(prop.new_content, encoding="utf-8")
        prop.applied = True
        self.memory.log_audit("coding", "apply_change", str(target), "ok", f"proposal={proposal_id}")
        return f"Applied change '{proposal_id}' to '{target.name}'. Rollback backup saved."

    def rollback_change(self, proposal_id: str) -> str:
        """Restore a file to its exact pre-modification state."""
        prop = self._proposals.get(proposal_id)
        if not prop or not prop.applied:
            raise KeyError(f"No applied proposal '{proposal_id}' available to rollback.")
        target = Path(prop.file_path)
        if prop.backup_path and Path(prop.backup_path).exists():
            shutil.copy2(prop.backup_path, target)
        else:
            target.write_text(prop.old_content, encoding="utf-8")
        prop.applied = False
        self.memory.log_audit("coding", "rollback", str(target), "ok", f"proposal={proposal_id}")
        return f"Rolled back '{target.name}' to pre-change state."

    @staticmethod
    def run_tests(test_path: str = "", timeout: int = 30) -> str:
        """Run existing unittest suite safely (never executes untrusted generated code)."""
        target = Path(test_path).resolve() if test_path else (BASE_DIR / "tests")
        if not target.exists():
            return f"Test path not found: {target}"
        cmd = [sys.executable, "-m", "unittest", "discover", "-s", str(target), "-v"] if target.is_dir() else [
            sys.executable, "-m", "unittest", str(target), "-v"
        ]
        try:
            proc = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout, cwd=str(BASE_DIR))
            out = (proc.stdout + "\n" + proc.stderr).strip()
            return f"TEST RUN ({'PASSED' if proc.returncode == 0 else 'FAILED'}):\n{out[-3000:]}"
        except subprocess.TimeoutExpired:
            return "Test run timed out."

    @staticmethod
    def _resolve_code_path(path_or_name: str, must_exist: bool = True) -> Path:
        raw = (path_or_name or "").strip().strip("\"'")
        p = Path(raw).expanduser()
        if not p.exists() and not p.is_absolute():
            cand = BASE_DIR / raw
            if cand.exists() or not must_exist:
                p = cand
        if must_exist and not p.exists():
            raise FileNotFoundError(f"Code file not found: {path_or_name}")
        return p.resolve()
