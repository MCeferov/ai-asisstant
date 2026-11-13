"""Tool registry: declaration, permission, dispatch.

Replaces a 267-line if/elif chain and the substring heuristic that used to
decide whether a tool had failed by looking for the word "hata" in its Turkish
output. Tools now return an explicit ToolResult, so success is a fact rather
than an inference — which is what makes the "never claim success without
verification" rule enforceable.
"""

from __future__ import annotations

import time
import traceback
from collections.abc import Callable
from dataclasses import dataclass, field

from agent.task import Cancelled, ConfirmationBroker, Permission, Task


@dataclass
class ToolResult:
    """Outcome of a tool call. `message` is what the model is told."""
    ok: bool
    message: str
    detail: str = ""
    data: dict = field(default_factory=dict)

    @classmethod
    def success(cls, message: str, detail: str = "", **data) -> ToolResult:
        return cls(True, message, detail, data)

    @classmethod
    def failure(cls, message: str, detail: str = "", **data) -> ToolResult:
        return cls(False, message, detail, data)


@dataclass
class ToolContext:
    """Everything a tool needs from the runtime, passed explicitly.

    Tools receive this rather than reaching for globals, which is what makes
    them testable without a live Gemini session or a Tk window.
    """
    task: Task | None = None
    confirmations: ConfirmationBroker | None = None
    log: Callable[[str], None] = lambda _m: None
    set_status: Callable[[str], None] = lambda _s: None
    ui: object | None = None
    reminders: object | None = None        # services.reminders.ReminderService

    def step(self, label: str, detail: str = "") -> None:
        if self.task is not None:
            self.task.start_step(label, detail)
        self.log(label)

    def done(self, label: str, ok: bool = True, detail: str = "") -> None:
        if self.task is not None:
            self.task.finish_step(label, ok=ok, detail=detail)

    def check_cancelled(self) -> None:
        if self.task is not None:
            self.task.check_cancelled()

    def sleep(self, seconds: float) -> bool:
        if self.task is not None:
            return self.task.sleep(seconds)
        time.sleep(seconds)
        return True


@dataclass(frozen=True)
class Tool:
    name: str
    description: str
    parameters: dict
    handler: Callable[[dict, ToolContext], ToolResult]
    permission: Permission = Permission.SAFE
    timeout: float = 60.0
    # Builds the human-readable confirmation prompt from the call arguments.
    confirm_summary: Callable[[dict], str] | None = None
    # Returns True when the user's own request already authorised this specific
    # call, so no separate confirmation is needed. Never consulted for
    # DESTRUCTIVE tools — those always ask.
    preauthorized: Callable[[dict], bool] | None = None
    # Steps shown in the UI while this tool runs.
    steps: tuple[str, ...] = ()
    # (max calls, per seconds). A live session once fired six browser searches
    # in four seconds while trying to read the answer back off the screen; the
    # limit turns that loop into a result the model has to report instead.
    rate_limit: tuple[int, float] | None = None

    def declaration(self) -> dict:
        return {
            "name": self.name,
            "description": self.description,
            "parameters": self.parameters,
        }


class ToolRegistry:
    def __init__(self):
        self._tools: dict[str, Tool] = {}
        self._calls: dict[str, list[float]] = {}

    def add(self, tool: Tool) -> Tool:
        if tool.name in self._tools:
            raise ValueError(f"duplicate tool: {tool.name}")
        self._tools[tool.name] = tool
        return tool

    def tool(self, **kwargs):
        """Decorator form: @registry.tool(name=..., description=..., ...)"""
        def decorator(handler):
            self.add(Tool(handler=handler, **kwargs))
            return handler
        return decorator

    def get(self, name: str) -> Tool | None:
        return self._tools.get(name)

    def names(self) -> list[str]:
        return sorted(self._tools)

    def declarations(self) -> list[dict]:
        return [t.declaration() for t in self._tools.values()]

    def by_permission(self, permission: Permission) -> list[str]:
        return sorted(n for n, t in self._tools.items() if t.permission is permission)

    def execute(self, name: str, args: dict, ctx: ToolContext) -> ToolResult:
        """Run a tool: gate on permission, execute, translate failures.

        Exceptions never escape — an agent that crashes on a tool error stops
        being an assistant. They are converted into a failed ToolResult that
        the model can reason about and retry.
        """
        tool = self.get(name)
        if tool is None:
            result = ToolResult.failure(f"Bilinməyən alət: {name}")
        else:
            result = self._run(tool, dict(args or {}), ctx)
        # Every path ends the task — refusals and rejected confirmations too.
        # Before, those returned early and the task card stayed on "running".
        if ctx.task is not None:
            if result.ok:
                ctx.task.succeed(result.message)
            else:
                ctx.task.fail(result.message)
        return result

    def _run(self, tool: Tool, args: dict, ctx: ToolContext) -> ToolResult:
        if tool.rate_limit is not None:
            limit, window = tool.rate_limit
            now = time.monotonic()
            recent = [t for t in self._calls.get(tool.name, []) if now - t < window]
            self._calls[tool.name] = recent
            if len(recent) >= limit:
                return ToolResult.failure(
                    f"{tool.name} son {int(window)} saniyədə artıq {limit} dəfə çağırıldı.",
                    "Təkrar etmə. Əlindəki nəticəni və ya bildiklərini istifadəçiyə de.",
                )

        if tool.steps and ctx.task is not None:
            ctx.task.set_steps(list(tool.steps))

        gate = self._confirm_if_needed(tool, args, ctx)
        if gate is not None:
            return gate

        if tool.rate_limit is not None:
            # Counted only when it really runs: a call the user rejected is
            # not a repeat.
            self._calls[tool.name].append(time.monotonic())
        try:
            ctx.check_cancelled()
            result = tool.handler(args, ctx)
        except Cancelled:
            if ctx.task is not None:
                ctx.task.cancel()
            return ToolResult.failure("Tapşırıq ləğv edildi.")
        except Exception as exc:
            traceback.print_exc()
            return ToolResult.failure(
                f"{tool.name} zamanı xəta baş verdi.", f"{type(exc).__name__}: {exc}"
            )

        if not isinstance(result, ToolResult):
            # A handler that returns a bare string is treated as success, but
            # only because it had no way to signal otherwise.
            result = ToolResult.success(str(result))
        return result

    def _confirm_if_needed(self, tool: Tool, args: dict,
                           ctx: ToolContext) -> ToolResult | None:
        """Ask the user before sensitive or destructive actions."""
        if tool.permission is Permission.SAFE:
            return None
        if ctx.confirmations is None:
            if tool.permission is Permission.DESTRUCTIVE:
                # Never run a destructive action with no way to ask.
                return ToolResult.failure(
                    "Bu əməliyyat təsdiq tələb edir, amma təsdiq mexanizmi əlçatan deyil."
                )
            return None

        from app_config import get_app_config_value

        if tool.permission is Permission.SENSITIVE:
            if not get_app_config_value("confirm_sensitive_actions", True):
                return None
            # The user's original instruction already covered this action.
            if tool.preauthorized is not None:
                try:
                    if tool.preauthorized(args):
                        ctx.log(f"{tool.name}: istifadəçi əvvəlcədən icazə verib")
                        return None
                except Exception:
                    pass  # a broken predicate must not skip the gate

        summary = tool.confirm_summary(args) if tool.confirm_summary else tool.name
        if ctx.task is not None:
            ctx.task.set_awaiting_confirmation(True)
        try:
            answer = ctx.confirmations.request(
                tool.name, summary, tool.description, tool.permission
            )
        finally:
            if ctx.task is not None:
                ctx.task.set_awaiting_confirmation(False)

        if answer is True:
            return None
        if answer is False:
            return ToolResult.failure("Əməliyyat ləğv edildi.", "İstifadəçi təsdiq etmədi.")
        return ToolResult.failure(
            "Təsdiq gözlənilirdi, cavab gəlmədi — əməliyyat edilmədi."
        )


registry = ToolRegistry()
