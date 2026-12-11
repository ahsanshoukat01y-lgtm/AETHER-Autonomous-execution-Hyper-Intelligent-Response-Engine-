"""
AETHER - Autonomous Execution & Hyper-Intelligent Response Engine
productivity.py — Stage 14: Productivity Assistant
  • Tasks & task completion
  • Notes (create, list, search, delete)
  • Reminders (schedule, list, check due)
  • Personal routines & application workflows
  • Daily summary
"""

from __future__ import annotations

from datetime import datetime
from typing import Callable, Optional

from core import AetherKernel, log


class ProductivityAssistant:
    """Manages tasks, notes, reminders, personal routines, and daily summaries."""

    def __init__(self, kernel: AetherKernel, engine=None):
        self.kernel = kernel
        self.memory = kernel.memory
        self.engine = engine

    # ── Tasks ─────────────────────────────────

    def add_task(self, description: str) -> str:
        desc = (description or "").strip()
        if not desc:
            raise ValueError("Task description cannot be empty.")
        self.memory.add_task(desc)
        return f"Task added: {desc}"

    def complete_task(self, query: str) -> str:
        matched = self.memory.complete_task_by_query(query)
        if not matched:
            return f"No pending task matched '{query}'."
        return f"Completed task: {matched['description']}"

    def list_tasks(self) -> str:
        tasks = self.memory.pending_tasks()
        if not tasks:
            return "No pending tasks. Clean slate — impressive."
        lines = [f"PENDING TASKS ({len(tasks)}):"]
        for i, t in enumerate(tasks[:15], 1):
            lines.append(f"  {i}. {t['description']}")
        return "\n".join(lines)

    # ── Notes ─────────────────────────────────

    def add_note(self, content: str, title: str = "") -> str:
        text = (content or "").strip()
        if not text:
            raise ValueError("Note content cannot be empty.")
        ttl = title.strip() or text[:40]
        self.memory.add_note(ttl, text)
        return f"Note saved: '{ttl}'."

    def list_notes(self) -> str:
        notes = self.memory.list_notes(limit=20)
        if not notes:
            return "No notes saved yet."
        lines = [f"SAVED NOTES ({len(notes)}):"]
        for n in notes:
            ts = n["updated_at"][:10]
            lines.append(f"  • [{ts}] {n['title']}: {n['content'][:90]}")
        return "\n".join(lines)

    def search_notes(self, query: str) -> str:
        hits = self.memory.search_notes(query)
        if not hits:
            return f"No notes matching '{query}'."
        lines = [f"NOTES MATCHING '{query}':"]
        for n in hits:
            lines.append(f"  • {n['title']}: {n['content'][:120]}")
        return "\n".join(lines)

    # ── Reminders ─────────────────────────────

    def add_reminder(self, description: str, remind_at: str = "") -> str:
        desc = (description or "").strip()
        if not desc:
            raise ValueError("Reminder description required.")
        when = (remind_at or "").strip() or datetime.now().strftime("%Y-%m-%d %H:%M")
        self.memory.add_reminder(desc, when)
        return f"Reminder set: '{desc}' ({when})."

    def list_reminders(self) -> str:
        rems = self.memory.pending_reminders()
        if not rems:
            return "No pending reminders."
        lines = [f"PENDING REMINDERS ({len(rems)}):"]
        for r in rems[:15]:
            lines.append(f"  • [{r['remind_at']}] {r['description']}")
        return "\n".join(lines)

    # ── Routines / Workflows ──────────────────

    def save_routine(self, name: str, steps: list[str]) -> str:
        clean_name = (name or "").strip().lower()
        clean_steps = [s.strip() for s in steps if s and s.strip()]
        if not clean_name or not clean_steps:
            raise ValueError("Routine name and at least one step are required.")
        self.memory.save_routine(clean_name, clean_steps)
        return f"Saved routine '{clean_name}' with {len(clean_steps)} step(s)."

    def list_routines(self) -> str:
        routines = self.memory.list_routines()
        if not routines:
            return "No personal routines saved yet."
        lines = [f"SAVED ROUTINES ({len(routines)}):"]
        for r in routines:
            lines.append(f"  • {r['name']}: " + " -> ".join(r["steps"]))
        return "\n".join(lines)

    def run_routine(self, name: str, executor: Optional[Callable[[str], str]] = None) -> str:
        steps = self.memory.get_routine(name)
        if not steps:
            return f"Routine '{name}' not found."
        outputs: list[str] = [f"Running routine '{name}' ({len(steps)} step(s)):"]
        for idx, step in enumerate(steps, 1):
            if executor is not None:
                res = executor(step)
            elif self.engine is not None and step.lower().startswith("open "):
                res = self.engine.open_app(step[5:].strip())
            else:
                res = f"Queued step: {step}"
            outputs.append(f"  {idx}. {step} -> {str(res).splitlines()[0]}")
        self.memory.log_audit("productivity", "run_routine", name, "ok", f"steps={len(steps)}")
        return "\n".join(outputs)

    # ── Daily Summary ─────────────────────────

    def daily_summary(self) -> str:
        tasks = self.memory.pending_tasks()
        rems = self.memory.pending_reminders()
        notes = self.memory.list_notes(limit=5)
        facts = self.memory.list_entities(limit=5)
        now = datetime.now().strftime("%A, %d %B %Y %I:%M %p")

        lines = [
            f"AETHER DAILY PRODUCTIVITY SUMMARY ({now})",
            "---------------------------------------------------",
            f"Pending Tasks    : {len(tasks)}",
        ]
        for t in tasks[:5]:
            lines.append(f"  • {t['description']}")
        lines.append(f"Pending Reminders: {len(rems)}")
        for r in rems[:5]:
            lines.append(f"  • [{r['remind_at']}] {r['description']}")
        lines.append(f"Recent Notes     : {len(notes)}")
        for n in notes[:3]:
            lines.append(f"  • {n['title']}")
        lines.append(f"Stored Facts     : {len(facts)}")
        return "\n".join(lines)
