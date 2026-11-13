"""MiraLive receive loop with a fake Gemini session — no network, no audio.

The bug this guards: tool calls were awaited inside the receive loop, so while
a tool waited for confirmation nothing else was read from the socket. The
spoken "bəli" sat unread and the confirmation timed out.
"""

import asyncio
import sys
import threading
import types
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import main as M  # noqa: E402
from agent.registry import Tool, ToolResult, registry  # noqa: E402
from agent.task import Permission  # noqa: E402
from services.history import History  # noqa: E402

N = types.SimpleNamespace


class FakeUI:
    muted = False

    def __init__(self):
        self.sound = N(set_voice_active=lambda v: None)
        self.logs: list[str] = []

    def __getattr__(self, name):           # set_task, set_state, write_debug, …
        return lambda *a, **k: None

    def write_log(self, text):
        self.logs.append(text)


class FakeSession:
    def __init__(self, messages):
        self.inbox: asyncio.Queue = asyncio.Queue()
        for m in messages:
            self.inbox.put_nowait(m)
        self.tool_responses = []
        self.responded = asyncio.Event()
        self.texts = []

    async def receive(self):
        yield await self.inbox.get()

    async def send_tool_response(self, function_responses):
        self.tool_responses.extend(function_responses)
        self.responded.set()

    async def send_realtime_input(self, **kw):
        self.texts.append(kw)


def message(*, tool_call=None, heard=None, turn_complete=False):
    sc = None
    if heard is not None or turn_complete:
        sc = N(interrupted=False, output_transcription=None,
               input_transcription=N(text=heard) if heard else None, turn_complete=turn_complete)
    return N(data=None, session_resumption_update=None, go_away=None,
             server_content=sc, tool_call=tool_call)


_ran = threading.Event()
registry.add(Tool(name="_test_confirmed_action", description="", parameters={"type": "object"},
                  handler=lambda a, c: (_ran.set(), ToolResult.success("edildi"))[1],
                  permission=Permission.SENSITIVE, confirm_summary=lambda a: "Edim?"))


def test_spoken_yes_reaches_a_tool_waiting_for_confirmation():
    async def scenario():
        ui = FakeUI()
        live = M.MiraLive(ui, History(enabled=False))  # never the user's file
        live._loop = asyncio.get_running_loop()
        call = N(function_calls=[N(name="_test_confirmed_action", args={}, id="1")])
        session = FakeSession([message(tool_call=call)])
        live.session = session
        receiver = asyncio.create_task(live._receive_audio())
        # The model asks; the user answers by voice while the tool is waiting.
        for _ in range(100):
            if live.confirmations.pending is not None:
                break
            await asyncio.sleep(0.02)
        assert live.confirmations.pending is not None, "confirmation never requested"
        await session.inbox.put(message(heard="bəli", turn_complete=True))
        try:
            await asyncio.wait_for(session.responded.wait(), timeout=5)
        finally:
            receiver.cancel()
        response = session.tool_responses[0].response
        assert response["success"] is True, response
        assert _ran.is_set()

    asyncio.run(scenario())


def test_session_drop_mid_tool_closes_the_task_and_answers_no():
    async def scenario():
        live = M.MiraLive(FakeUI(), History(enabled=False))
        live._loop = asyncio.get_running_loop()
        call = N(function_calls=[N(name="_test_confirmed_action", args={}, id="2")])
        session = FakeSession([message(tool_call=call)])
        live.session = session
        receiver = asyncio.create_task(live._receive_audio())
        for _ in range(100):
            if live.confirmations.pending is not None:
                break
            await asyncio.sleep(0.02)
        receiver.cancel()                         # the socket dropped
        await asyncio.sleep(0.3)
        assert live.confirmations.pending is None, "confirmation left hanging"
        assert live.current_task is None

    asyncio.run(scenario())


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
    print(f"\n{'ALL PASSED' if not failures else f'{failures} FAILED'}")
    sys.exit(1 if failures else 0)
