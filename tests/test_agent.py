"""Tool registry, permissions, confirmation and cancellation.

These cover the safety-critical paths: a destructive tool must not run without
an explicit approval, a rejected confirmation must not execute, and a cancelled
task must actually stop.
"""

import sys
import threading
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from agent.registry import Tool, ToolContext, ToolRegistry, ToolResult  # noqa: E402
from agent.task import (  # noqa: E402
    Cancelled, ConfirmationBroker, Permission, StepStatus, Task, TaskStatus,
)


def _registry_with(permission, handler=None, summary=None) -> ToolRegistry:
    reg = ToolRegistry()
    reg.add(Tool(
        name="act", description="test tool", parameters={"type": "object"},
        handler=handler or (lambda a, c: ToolResult.success("did it")),
        permission=permission,
        confirm_summary=summary or (lambda a: "Do it?"),
    ))
    return reg


# ── Task state ───────────────────────────────────────────────────────────────

def test_task_progress_and_steps():
    task = Task("t", ["a", "b", "c"])
    task.start_step("a")
    assert task.snapshot().steps[0].status is StepStatus.ACTIVE
    task.finish_step("a")
    task.start_step("b")
    done, total = task.snapshot().progress
    assert (done, total) == (1, 3)


def test_starting_a_step_closes_the_previous_one():
    task = Task("t", ["a", "b"])
    task.start_step("a")
    task.start_step("b")
    assert task.snapshot().steps[0].status is StepStatus.DONE


def test_succeed_completes_remaining_steps():
    task = Task("t", ["a", "b"])
    task.start_step("a")
    task.succeed()
    snap = task.snapshot()
    assert snap.status is TaskStatus.DONE
    assert all(s.status is StepStatus.DONE for s in snap.steps)


def test_cancel_is_visible_and_sticky():
    task = Task("t", ["a"])
    task.cancel()
    assert task.cancelled
    assert task.snapshot().status is TaskStatus.CANCELLED
    # A late success must not resurrect a cancelled task.
    task.succeed()
    assert task.snapshot().status is TaskStatus.CANCELLED


def test_check_cancelled_raises_so_tools_unwind():
    task = Task("t")
    task.cancel()
    try:
        task.check_cancelled()
    except Cancelled:
        return
    raise AssertionError("check_cancelled did not raise")


def test_sleep_returns_early_when_cancelled():
    task = Task("t")
    threading.Timer(0.05, task.cancel).start()
    started = time.monotonic()
    completed = task.sleep(3.0)
    assert not completed, "sleep claimed to finish despite cancellation"
    assert time.monotonic() - started < 1.0, "sleep did not return early"


# ── Permissions ──────────────────────────────────────────────────────────────

def test_safe_tool_runs_without_confirmation():
    reg = _registry_with(Permission.SAFE)
    result = reg.execute("act", {}, ToolContext(confirmations=ConfirmationBroker()))
    assert result.ok


def test_destructive_tool_refuses_when_no_broker_exists():
    # Without a way to ask, the only safe answer is no.
    reg = _registry_with(Permission.DESTRUCTIVE)
    result = reg.execute("act", {}, ToolContext(confirmations=None))
    assert not result.ok


def test_rejected_confirmation_does_not_execute():
    ran = []
    reg = _registry_with(Permission.DESTRUCTIVE,
                         handler=lambda a, c: (ran.append(1), ToolResult.success("ran"))[1])
    broker = ConfirmationBroker()
    threading.Timer(0.1, lambda: broker.resolve(False)).start()
    result = reg.execute("act", {}, ToolContext(confirmations=broker))
    assert not result.ok
    assert not ran, "SECURITY: destructive handler ran after rejection"


def test_approved_confirmation_executes():
    ran = []
    reg = _registry_with(Permission.DESTRUCTIVE,
                         handler=lambda a, c: (ran.append(1), ToolResult.success("ran"))[1])
    broker = ConfirmationBroker()
    threading.Timer(0.1, lambda: broker.resolve(True)).start()
    result = reg.execute("act", {}, ToolContext(confirmations=broker))
    assert result.ok and ran


def test_confirmation_summary_describes_the_actual_arguments():
    seen = {}
    reg = _registry_with(Permission.SENSITIVE,
                         summary=lambda a: seen.setdefault("text", f"send {a['msg']}"))
    broker = ConfirmationBroker()
    broker.set_listener(lambda c: seen.setdefault("shown", c.summary if c else None))
    threading.Timer(0.1, lambda: broker.resolve(True)).start()
    reg.execute("act", {"msg": "hello"}, ToolContext(confirmations=broker))
    assert seen.get("shown") == "send hello"


def test_second_confirmation_is_refused_not_queued():
    # On a voice interface a queued second "yes" is ambiguous.
    broker = ConfirmationBroker()
    threading.Thread(
        target=lambda: broker.request("a", "first", "", Permission.SENSITIVE, timeout=2),
        daemon=True).start()
    time.sleep(0.15)
    answer = broker.request("b", "second", "", Permission.SENSITIVE, timeout=0.5)
    assert answer is False
    broker.resolve(False)


# ── Dispatch ─────────────────────────────────────────────────────────────────

def test_unknown_tool_fails_cleanly():
    assert not ToolRegistry().execute("nope", {}, ToolContext()).ok


def test_handler_exception_becomes_a_failed_result():
    def boom(args, ctx):
        raise RuntimeError("kaboom")

    reg = _registry_with(Permission.SAFE, handler=boom)
    result = reg.execute("act", {}, ToolContext())
    assert not result.ok
    assert "kaboom" in result.detail


def test_cancelled_handler_reports_cancellation_not_failure():
    def slow(args, ctx):
        ctx.check_cancelled()
        return ToolResult.success("done")

    reg = _registry_with(Permission.SAFE, handler=slow)
    task = Task("t")
    task.cancel()
    result = reg.execute("act", {}, ToolContext(task=task))
    assert not result.ok
    assert "ləğv" in result.message.lower()


def test_duplicate_registration_is_rejected():
    reg = _registry_with(Permission.SAFE)
    try:
        reg.add(Tool(name="act", description="", parameters={},
                     handler=lambda a, c: ToolResult.success("")))
    except ValueError:
        return
    raise AssertionError("duplicate tool name was accepted")


def test_real_registry_permissions_are_sane():
    import computer  # noqa: F401
    import agent.tools  # noqa: F401
    from agent.registry import registry

    destructive = registry.by_permission(Permission.DESTRUCTIVE)
    sensitive = registry.by_permission(Permission.SENSITIVE)
    assert "steam_uninstall_game" in destructive
    assert "send_message" in sensitive, "sending a message must be gated"
    # Nothing that writes to the outside world may be classified SAFE.
    safe = set(registry.by_permission(Permission.SAFE))
    assert not safe & {"send_message", "steam_uninstall_game", "run_system_command"}


def test_every_outcome_ends_the_task():
    """Refusals, unknown tools and rejected confirmations used to leave the task
    RUNNING, so the UI card stayed on "Dayandır" forever."""
    for name, reg, broker_answer in (
        ("unknown", ToolRegistry(), None),
        ("act", _registry_with(Permission.SENSITIVE), False),
    ):
        task = Task("t", [])
        broker = ConfirmationBroker()
        if broker_answer is not None:
            threading.Timer(0.05, lambda b=broker: b.resolve(broker_answer)).start()
        result = reg.execute(name, {}, ToolContext(task=task, confirmations=broker))
        assert not result.ok
        assert task.snapshot().status is TaskStatus.FAILED, (name, task.snapshot().status)


def test_late_success_does_not_overwrite_a_failure():
    task = Task("t", ["a"])
    task.fail("vaxt bitdi")
    task.succeed("gec gələn nəticə")
    assert task.snapshot().status is TaskStatus.FAILED


def test_rejected_calls_do_not_count_toward_the_rate_limit():
    reg = ToolRegistry()
    reg.add(Tool(name="send", description="", parameters={"type": "object"},
                 handler=lambda a, c: ToolResult.success("ok"), permission=Permission.SENSITIVE,
                 confirm_summary=lambda a: "?", rate_limit=(1, 30.0)))
    broker = ConfirmationBroker()
    threading.Timer(0.05, lambda: broker.resolve(False)).start()
    assert not reg.execute("send", {}, ToolContext(confirmations=broker)).ok
    threading.Timer(0.05, lambda: broker.resolve(True)).start()
    assert reg.execute("send", {}, ToolContext(confirmations=broker)).ok, "rejection counted as a call"


def test_rate_limited_tool_refuses_the_loop_and_says_why():
    reg = ToolRegistry()
    calls = []
    reg.add(Tool(name="search", description="", parameters={"type": "object"},
                 handler=lambda a, c: calls.append(1) or ToolResult.success("ok"),
                 rate_limit=(2, 30.0)))
    results = [reg.execute("search", {}, ToolContext()) for _ in range(4)]
    assert [r.ok for r in results] == [True, True, False, False]
    assert len(calls) == 2, "the handler must not run once the limit is hit"
    assert "Təkrar etmə" in results[2].detail


def test_enter_in_a_chat_app_is_refused_outside_send_message():
    import agent.tools as T
    import computer as C
    from computer.desktop import WindowInfo

    whatsapp = WindowInfo(1, "WhatsApp", 1, "WhatsApp.Root.exe", (0, 0, 10, 10), False)
    typed = []
    real = (C.get_active_window, C.type_text, C.press_key)
    C.get_active_window = lambda: whatsapp
    C.type_text = lambda t: typed.append(t)
    C.press_key = lambda k: typed.append(k) or True
    try:
        ctx = ToolContext()
        r1 = T.registry.execute("type_text", {"text": "salam", "press_enter": True}, ctx)
        r2 = T.registry.execute("press_key", {"key": "enter"}, ctx)
        r3 = T.registry.execute("type_text", {"text": "salam"}, ctx)   # no send: allowed
    finally:
        C.get_active_window, C.type_text, C.press_key = real
    assert not r1.ok and not r2.ok and "send_message" in r1.message
    assert r3.ok and typed == ["salam"], typed


if __name__ == "__main__":
    failures = 0
    for name, fn in sorted(globals().items()):
        if name.startswith("test_") and callable(fn):
            try:
                fn()
                print(f"  PASS  {name}")
            except AssertionError as exc:
                failures += 1
                print(f"  FAIL  {name}: {exc}")
            except Exception as exc:
                failures += 1
                print(f"  ERROR {name}: {type(exc).__name__}: {exc}")
    print(f"\n{'ALL PASSED' if not failures else f'{failures} FAILED'}")
    sys.exit(1 if failures else 0)
