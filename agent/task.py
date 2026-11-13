"""Task state, cancellation, and confirmation.

One module rather than three, because these three concerns are the same
object viewed from different sides: a task holds steps, a task can be
cancelled, and a task may be waiting on a confirmation. Splitting them would
mean three files that all import each other.

Threading: a task is written by the worker thread that runs the tool and read
by the Tk thread that paints the UI, so every mutation takes the lock and the
UI is handed an immutable snapshot.
"""

from __future__ import annotations

import threading
import time
from dataclasses import dataclass, field
from enum import Enum


# How long a confirmation waits for the user. Tool timeouts must allow for it.
CONFIRMATION_TIMEOUT = 90.0


class StepStatus(str, Enum):
    PENDING = "pending"
    ACTIVE = "active"
    DONE = "done"
    FAILED = "failed"
    SKIPPED = "skipped"


class TaskStatus(str, Enum):
    RUNNING = "running"
    AWAITING_CONFIRMATION = "awaiting_confirmation"
    DONE = "done"
    FAILED = "failed"
    CANCELLED = "cancelled"


class Permission(str, Enum):
    """How much damage a tool can do if the model gets it wrong."""
    SAFE = "safe"              # read-only or trivially reversible
    SENSITIVE = "sensitive"    # visible to other people, or hard to retract
    DESTRUCTIVE = "destructive"  # deletes or uninstalls


class Cancelled(Exception):
    """Raised inside a tool when the user cancels."""


@dataclass(frozen=True)
class StepSnapshot:
    label: str
    status: StepStatus
    detail: str = ""


@dataclass(frozen=True)
class TaskSnapshot:
    """Immutable view handed to the UI."""
    title: str
    status: TaskStatus
    steps: tuple[StepSnapshot, ...]
    detail: str = ""
    error: str = ""
    started_at: float = 0.0

    @property
    def active_index(self) -> int:
        for i, step in enumerate(self.steps):
            if step.status is StepStatus.ACTIVE:
                return i
        return -1

    @property
    def progress(self) -> tuple[int, int]:
        done = sum(1 for s in self.steps
                   if s.status in (StepStatus.DONE, StepStatus.SKIPPED))
        return done, len(self.steps)


class Task:
    """A multi-step operation the user can watch and cancel."""

    def __init__(self, title: str, steps: list[str] | None = None):
        self._lock = threading.RLock()
        self._title = title
        self._steps: list[list] = [[label, StepStatus.PENDING, ""] for label in (steps or [])]
        self._status = TaskStatus.RUNNING
        self._detail = ""
        self._error = ""
        self._started_at = time.time()
        self._cancel = threading.Event()

    # ── Cancellation ────────────────────────────────────────────────────────
    def cancel(self) -> None:
        with self._lock:
            if self._status in (TaskStatus.DONE, TaskStatus.FAILED):
                return
            self._status = TaskStatus.CANCELLED
        self._cancel.set()

    @property
    def cancelled(self) -> bool:
        return self._cancel.is_set()

    def check_cancelled(self) -> None:
        """Call between steps of a long tool; raises so the tool unwinds."""
        if self._cancel.is_set():
            raise Cancelled("Tapşırıq ləğv edildi.")

    def sleep(self, seconds: float) -> bool:
        """Interruptible wait. Returns False if cancelled during the wait."""
        return not self._cancel.wait(seconds)

    # ── Steps ───────────────────────────────────────────────────────────────
    def set_steps(self, labels: list[str]) -> None:
        with self._lock:
            self._steps = [[label, StepStatus.PENDING, ""] for label in labels]

    def start_step(self, index_or_label: int | str, detail: str = "") -> None:
        with self._lock:
            index = self._resolve(index_or_label)
            if index is None:
                return
            for i, step in enumerate(self._steps):
                if step[1] is StepStatus.ACTIVE and i != index:
                    step[1] = StepStatus.DONE
            self._steps[index][1] = StepStatus.ACTIVE
            self._steps[index][2] = detail

    def finish_step(self, index_or_label: int | str, *, ok: bool = True,
                    detail: str = "") -> None:
        with self._lock:
            index = self._resolve(index_or_label)
            if index is None:
                return
            self._steps[index][1] = StepStatus.DONE if ok else StepStatus.FAILED
            if detail:
                self._steps[index][2] = detail

    def _resolve(self, index_or_label: int | str) -> int | None:
        if isinstance(index_or_label, int):
            return index_or_label if 0 <= index_or_label < len(self._steps) else None
        for i, step in enumerate(self._steps):
            if step[0] == index_or_label:
                return i
        return None

    # ── Outcome ─────────────────────────────────────────────────────────────
    def _finished(self) -> bool:
        # The first outcome wins: a late "success" from a tool thread that kept
        # running after its timeout must not turn a reported failure into DONE.
        return self._status in (TaskStatus.DONE, TaskStatus.FAILED, TaskStatus.CANCELLED)

    def succeed(self, detail: str = "") -> None:
        with self._lock:
            if self._finished():
                return
            for step in self._steps:
                if step[1] in (StepStatus.ACTIVE, StepStatus.PENDING):
                    step[1] = StepStatus.DONE
            self._status = TaskStatus.DONE
            self._detail = detail or self._detail

    def fail(self, error: str) -> None:
        with self._lock:
            if self._finished():
                return
            for step in self._steps:
                if step[1] is StepStatus.ACTIVE:
                    step[1] = StepStatus.FAILED
            self._status = TaskStatus.FAILED
            self._error = error

    def set_detail(self, detail: str) -> None:
        with self._lock:
            self._detail = detail

    def set_awaiting_confirmation(self, waiting: bool) -> None:
        with self._lock:
            if self._status in (TaskStatus.DONE, TaskStatus.FAILED, TaskStatus.CANCELLED):
                return
            self._status = (TaskStatus.AWAITING_CONFIRMATION if waiting
                            else TaskStatus.RUNNING)

    def snapshot(self) -> TaskSnapshot:
        with self._lock:
            return TaskSnapshot(
                title=self._title,
                status=self._status,
                steps=tuple(StepSnapshot(s[0], s[1], s[2]) for s in self._steps),
                detail=self._detail,
                error=self._error,
                started_at=self._started_at,
            )


# ── Confirmation ─────────────────────────────────────────────────────────────

@dataclass
class PendingConfirmation:
    """A specific action awaiting a yes/no.

    Bound to the exact tool call it describes — approving one action must never
    authorise a different one that arrives later.
    """
    tool: str
    summary: str
    detail: str
    permission: Permission
    created_at: float = field(default_factory=time.time)
    _event: threading.Event = field(default_factory=threading.Event, repr=False)
    _approved: bool = False

    def approve(self) -> None:
        self._approved = True
        self._event.set()

    def reject(self) -> None:
        self._approved = False
        self._event.set()

    def wait(self, timeout: float) -> bool | None:
        """True approved, False rejected, None timed out."""
        if not self._event.wait(timeout):
            return None
        return self._approved


class ConfirmationBroker:
    """Holds at most one pending confirmation and routes the answer back.

    A single slot is intentional: two simultaneous confirmations on a voice
    interface cannot be told apart by the user ("yes" — to which one?).
    """

    def __init__(self):
        self._lock = threading.Lock()
        self._pending: PendingConfirmation | None = None
        self._listener = None  # called with (PendingConfirmation | None)

    def set_listener(self, callback) -> None:
        self._listener = callback

    @property
    def pending(self) -> PendingConfirmation | None:
        with self._lock:
            return self._pending

    def request(self, tool: str, summary: str, detail: str,
                permission: Permission, *, timeout: float = CONFIRMATION_TIMEOUT) -> bool | None:
        confirmation = PendingConfirmation(tool, summary, detail, permission)
        with self._lock:
            if self._pending is not None:
                return False  # another action is already waiting; refuse rather than queue
            self._pending = confirmation
        self._notify(confirmation)
        try:
            return confirmation.wait(timeout)
        finally:
            with self._lock:
                if self._pending is confirmation:
                    self._pending = None
            self._notify(None)

    def resolve(self, approved: bool) -> bool:
        """Answer the pending confirmation. Returns False if nothing is waiting."""
        with self._lock:
            confirmation = self._pending
        if confirmation is None:
            return False
        confirmation.approve() if approved else confirmation.reject()
        return True

    def _notify(self, confirmation) -> None:
        if self._listener is None:
            return
        try:
            self._listener(confirmation)
        except Exception as exc:
            print(f"[confirm] listener failed: {exc}")
