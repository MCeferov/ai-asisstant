#!/usr/bin/env python3
"""
MIRA Windows — Gercek zamanli sesli yardimci cekirdegi
Windows ortamina uyarlanmis calisma akisi
"""

import asyncio
import datetime
import logging
import sys
import threading
import time
import os
import queue
import re
from pathlib import Path

# Console output carries Azerbaijani text; a cp1252 console raises
# UnicodeEncodeError on 'ə' and takes the process down with it.
for _stream in (sys.stdout, sys.stderr):
    try:
        _stream.reconfigure(encoding="utf-8", errors="replace")
    except (AttributeError, OSError):
        pass

import pyaudio  # type: ignore[reportMissingModuleSource]

import computer
from services.audio_playback import PcmPlaybackWriter
from services.pyaudio_shared import get_pyaudio
from google import genai  # type: ignore[reportMissingImports]
from google.genai import types  # type: ignore[reportMissingImports]

from app_config import (
    get_app_config_value,
    get_assistant_display_name,
    get_assistant_speech_name,
    redact,
)
from ui import MiraUI
from memory.memory_manager import load_memory, format_memory_for_prompt
from services.user_location import format_location_context
from services.notification_hub import start_notification_hub

import agent.tools  # noqa: F401  — importing registers every tool
from agent import language
from agent.registry import ToolContext, ToolResult, registry
from agent.task import CONFIRMATION_TIMEOUT, ConfirmationBroker, Permission, Task

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s %(levelname)-7s %(name)s: %(message)s",
    datefmt="%H:%M:%S",
)
log = logging.getLogger("mira")

# comtypes (pulled in by uiautomation) logs its cache setup at INFO on every
# start, which buries our own output.
for _noisy in ("comtypes", "comtypes.client", "comtypes.client._code_cache"):
    logging.getLogger(_noisy).setLevel(logging.WARNING)

# Argument values can contain message bodies and contact names; keep them out
# of logs beyond what is needed to identify the call.
_SENSITIVE_ARG_KEYS = {"message", "value", "command"}


def _safe_args(args: dict) -> dict:
    return {
        k: (f"<{len(str(v))} chars>" if k in _SENSITIVE_ARG_KEYS else v)
        for k, v in (args or {}).items()
    }


def _task_title(tool_name: str, args: dict) -> str:
    """Human-readable task title for the UI — never an internal function name."""
    titles = {
        "send_message": lambda a: f"{a.get('app', 'Mesaj').title()} — mesaj göndərilir",
        "open_chat": lambda a: f"{a.get('app', 'Söhbət').title()} — söhbət açılır",
        "read_messages": lambda a: f"{a.get('app', 'Mesaj').title()} — mesajlar oxunur",
        "open_app": lambda a: f"{a.get('app_name', 'Tətbiq')} açılır",
        "close_app": lambda a: f"{a.get('app_name', 'Tətbiq')} bağlanır",
        "steam_launch_game": lambda a: f"Steam — {a.get('game', 'oyun')} başladılır",
        "steam_install_game": lambda a: f"Steam — {a.get('game', 'oyun')} yüklənir",
        "steam_uninstall_game": lambda a: f"Steam — {a.get('game', 'oyun')} silinir",
        "browser_control": lambda a: "Brauzer",
        "play_media": lambda a: "Media oynadılır",
    }
    builder = titles.get(tool_name)
    if builder is None:
        return tool_name.replace("_", " ").capitalize()
    try:
        return builder(args or {})
    except Exception:
        return tool_name

# ── Paths ───────────────────────────────────────────────────────────────────
BASE_DIR        = Path(__file__).resolve().parent
PROMPT_PATH     = BASE_DIR / "core" / "prompt.txt"


CONTROL_TOKEN_RE = re.compile(r"<ctrl\d+>", re.IGNORECASE)


class ReconnectRequested(Exception):
    """Ses degisimi veya yeniden baglanti istegi."""


_PENDING_ALERTS: list[tuple[str, ...]] = []
_PENDING_LOCK = threading.Lock()

# ── Model ───────────────────────────────────────────────────────────────────
# Measured 2026-11-13 with spoken Azerbaijani commands (TTS clips streamed at
# real time): gemini-3.8-live understood 6/6 and reacted 0.6–0.8 s after the
# user stopped speaking; gemini-2.5-flash-native-audio understood 5/6 (once
# transcribing Korean) and reacted after 1.7–2.6 s. Overridable via config.
DEFAULT_LIVE_MODEL = "models/gemini-3.8-live"
# After playback ends the speaker still drains ~170 ms of buffered audio; the
# mic stays closed a little longer so MIRA does not hear its own last words.
ECHO_TAIL_SEC = 0.3
# Playback-queue marker: drop whatever is buffered (user interrupted).
_CLEAR = object()

# ── Audio ───────────────────────────────────────────────────────────────────
FORMAT           = pyaudio.paInt16
CHANNELS         = 1
SEND_SAMPLE_RATE = 16000
RECV_SAMPLE_RATE = 24000
CHUNK_SIZE       = 1024
OUTPUT_FRAMES_PER_BUFFER = 4096
pya              = get_pyaudio()

# ── Tool tanımları ──────────────────────────────────────────────────────────
TOOL_DECLARATIONS = registry.declarations()  # built from agent/tools.py


def get_api_key() -> str:
    from app_config import get_gemini_api_key

    return get_gemini_api_key()


def load_system_prompt() -> str:
    try:
        return PROMPT_PATH.read_text(encoding="utf-8")
    except Exception:
        return (
            "Sen MIRA'sin — Windows'ta çalışan kişisel AI asistanı. "
            "Türkçe konuş. Kısa ve net yanıtlar ver. "
            "Araçları kullanarak görevleri tamamla, asla taklit etme."
        )


class MiraLive:
    def __init__(self, ui: MiraUI, history=None):
        from services.history import History

        self.history = history or History(enabled=bool(get_app_config_value("save_history", True)))
        self.ui             = ui
        self.session        = None
        self._playback_q: queue.Queue | None = None
        self._pending_frames: list[bytes] = []
        self._tool_tasks: set[asyncio.Task] = set()
        # Set when the user interrupts: the rest of the current model turn is
        # dropped instead of being played after the interruption.
        self._drop_turn_audio = False
        self._last_audio_sent = 0.0
        self.out_queue      = None
        self._loop          = None
        self._is_speaking   = False
        self._speaking_lock = threading.Lock()
        self._connected_voice = ""
        self._reconnect_requested = False
        self._last_proactive_at = 0.0
        self._proactive_gap_sec = 2.5
        self._mic_open_at = 0.0          # monotonic time the mic may reopen
        # Session resumption: reconnecting with this handle keeps the
        # conversation, so a dropped socket no longer resets what was said.
        self._resume_handle: str | None = None

        # Agent state: at most one task in flight, at most one confirmation.
        self.current_task: Task | None = None
        self.confirmations = ConfirmationBroker()
        from services.reminders import ReminderService

        self.reminders = ReminderService(self._on_reminder_due)
        self.reminders.start()
        self.confirmations.set_listener(self._on_confirmation_change)

        self.ui.on_confirm_response = self.confirmations.resolve
        self.ui.on_cancel_task = self.cancel_current_task
        self.ui.on_interrupt = self.interrupt
        self.ui.on_text_command  = self._on_text_command
        self.ui.on_pause_toggle  = self._on_pause_toggle
        self.ui.on_effects_state_change = self._on_effects_state_change
        self.ui.on_voice_change = self._on_voice_change
        self.ui.on_assistant_rename = self._on_assistant_rename
        self._paused             = False

    def _on_pause_toggle(self, paused: bool):
        self._paused = paused

    def _on_confirmation_change(self, confirmation) -> None:
        """Surface a pending confirmation — spoken first, shown second.

        This is a voice assistant: reading the question aloud and accepting
        "bəli"/"xeyr" is the natural interaction. The panel is there for when
        the user prefers to click, not as the primary channel.
        """
        self.ui.set_confirmation(confirmation)
        if confirmation is None:
            return
        summary = " ".join(str(confirmation.summary or "").split())
        if not summary:
            return
        self._speak_proactive(
            f"[SİSTEM: İstifadəçidən təsdiq lazımdır. Bunu qısa şəkildə ucadan soruş "
            f"və 'bəli' və ya 'xeyr' gözlə: {summary}]",
            force=True,
        )

    def cancel_current_task(self) -> bool:
        """Stop whatever is running. Safe to call from any thread."""
        cancelled = False
        task = self.current_task
        if task is not None and not task.cancelled:
            task.cancel()
            self.ui.set_task(task.snapshot())
            cancelled = True
        # A task blocked on a confirmation is cancelled by rejecting it.
        if self.confirmations.pending is not None:
            self.confirmations.resolve(False)
            cancelled = True
        if cancelled:
            log.info("task cancelled by user")
        return cancelled

    def _on_effects_state_change(self, enabled: bool):
        pass

    def _on_voice_change(self, _voice: str):
        self._resume_handle = None       # new voice/identity needs a fresh session
        self._reconnect_requested = True

    def _on_assistant_rename(self):
        self._resume_handle = None
        self._reconnect_requested = True

    def _send_text(self, text: str) -> bool:
        """Send a text turn from any thread.

        Uses realtime text input: the 3.x Live models reject
        send_client_content turns outright (error 1007), and realtime text
        works on every Live model.
        """
        loop, session = self._loop, self.session
        if not loop or not session:
            return False
        fut = asyncio.run_coroutine_threadsafe(session.send_realtime_input(text=text), loop)

        def report(f):
            if f.exception() is not None:
                log.warning("text send failed: %s", f.exception())

        fut.add_done_callback(report)
        return True

    def _send_identity_bootstrap(self):
        """Greet once per fresh session (not on a resumed one)."""
        name = get_assistant_speech_name()
        self._send_text(
            f"[SİSTEM: Bağlantı quruldu. Adın {name}. İstifadəçiyə Azərbaycan dilində "
            f"'Salam, mən {name}, dinləyirəm' de. Yalnız bu adı işlət.]"
        )

    def _proactive_speak_enabled(self, *, whatsapp: bool = False) -> bool:
        if whatsapp:
            raw = get_app_config_value("whatsapp_inbox_speak", True)
        else:
            raw = get_app_config_value("realtime_notification_speak", True)
        return raw not in (False, "false", "0", 0, "off")

    def _speak_proactive(self, prompt: str, *, whatsapp: bool = False,
                         force: bool = False):
        """Say something the user did not ask for.

        `force` is for confirmations: the notification rate limit and the
        "already speaking" guard exist to stop chatter, but a question the user
        must answer before work continues cannot be dropped.
        """
        if not force:
            with self._speaking_lock:
                if self._is_speaking:
                    return
            if not self._proactive_speak_enabled(whatsapp=whatsapp):
                return
            now = time.monotonic()
            if now - self._last_proactive_at < self._proactive_gap_sec:
                return
            self._last_proactive_at = now
        if self._paused:
            return
        self._send_text(prompt)

    def notify_whatsapp_incoming(self, sender: str, preview: str = ""):
        """Gelen WhatsApp mesajini UI ve sesli cekirdege bildirir."""
        self.ui.announce_whatsapp_incoming(sender, preview)
        sender_clean = " ".join(str(sender or "").split()).strip() or "Bir kisi"
        preview_clean = " ".join(str(preview or "").split()).strip()
        if not self._proactive_speak_enabled(whatsapp=True):
            return
        if preview_clean:
            prompt = (
                f"İstifadəçi soruşmadan bir cümlə ilə Azərbaycan dilində səsli bildiriş ver. "
                f"Adin {get_assistant_speech_name()}. {sender_clean} WhatsApp'tan yazdi: {preview_clean}"
            )
        else:
            prompt = (
                f"İstifadəçi soruşmadan bir cümlə ilə Azərbaycan dilində səsli bildiriş ver. "
                f"Adin {get_assistant_speech_name()}. {sender_clean} WhatsApp'tan mesaj gonderdi."
            )
        self._speak_proactive(prompt, whatsapp=True)

    def notify_system_notification(self, app: str, title: str, body: str = ""):
        self.ui.announce_notification(app, title, body)
        if not self._proactive_speak_enabled(whatsapp=False):
            return
        app_clean = " ".join(str(app or "").split()).strip() or "Bir uygulama"
        title_clean = " ".join(str(title or "").split()).strip()
        body_clean = " ".join(str(body or "").split()).strip()
        detail = body_clean or title_clean
        if detail and title_clean and body_clean:
            detail = f"{title_clean}. {body_clean}"
        elif title_clean:
            detail = title_clean
        prompt = (
            f"İstifadəçi soruşmadan bir cümlə ilə Azərbaycan dilində səsli bildiriş ver. "
            f"Adin {get_assistant_speech_name()}. {app_clean} bildirimi: {detail}"
        )
        self._speak_proactive(prompt, whatsapp=False)

    def flush_pending_alerts(self):
        with _PENDING_LOCK:
            pending = list(_PENDING_ALERTS)
            _PENDING_ALERTS.clear()
        for item in pending:
            kind = item[0]
            if kind == "whatsapp":
                self.notify_whatsapp_incoming(item[1], item[2] if len(item) > 2 else "")
            elif kind == "generic":
                self.notify_system_notification(
                    item[1], item[2], item[3] if len(item) > 3 else ""
                )
            elif kind == "reminder":
                self._announce_reminder(item[1], item[2] == "late")

    def _on_reminder_due(self, reminder, late: bool) -> None:
        """Scheduler thread: show it now, say it as soon as there is a session."""
        self.ui.write_log(f"SYS: ⏰ Xatırlatma: {reminder.text}" + (" (gecikmiş)" if late else ""))
        self.ui.bring_to_front()
        try:
            import winsound

            winsound.MessageBeep(winsound.MB_ICONASTERISK)
        except RuntimeError:
            pass
        if self.session is None:
            _enqueue_alert(("reminder", reminder.text, "late" if late else ""))
            return
        self._announce_reminder(reminder.text, late)

    def _announce_reminder(self, text: str, late: bool) -> None:
        note = " Proqram bağlı olduğu üçün bu xatırlatma gecikib — bunu da qeyd et." if late else ""
        self._speak_proactive(
            f"[SİSTEM: Xatırlatma vaxtıdır. İstifadəçiyə qısa və aydın de: {text}.{note}]",
            force=True,
        )

    def _on_text_command(self, text: str):
        if self._paused:
            return

        # A typed "dayan"/"stop" must cancel immediately rather than travel to
        # the model and come back as a tool call.
        if language.is_cancel_phrase(text):
            if self.cancel_current_task():
                self.ui.write_log("SYS: Tapşırıq ləğv edildi.")
            else:
                self.ui.write_log("SYS: Ləğv ediləcək aktiv tapşırıq yoxdur.")
            return

        answer = language.confirmation_answer(text)
        if answer is not None and self.confirmations.pending is not None:
            self.confirmations.resolve(answer)
            self.ui.write_log(f"SYS: {'Təsdiqləndi' if answer else 'Ləğv edildi'}.")
            return

        self.ui.write_log(f"Siz: {text}")
        self.history.append("user", text)
        if not self._send_text(text):
            self.ui.write_log("ERR: MIRA bağlantısı hələ hazır deyil.")

    def _play(self, item) -> None:
        q = self._playback_q
        if q is not None:
            q.put(item)

    async def _interrupt_audio(self):
        self._drop_turn_audio = True
        q = self._playback_q
        if q is not None:
            while True:
                try:
                    q.get_nowait()
                except queue.Empty:
                    break
            q.put(_CLEAR)
        self.set_speaking(False)


    def set_speaking(self, value: bool):
        with self._speaking_lock:
            self._is_speaking = value
            if not value:
                self._mic_open_at = time.monotonic() + ECHO_TAIL_SEC
        try:
            self.ui.sound.set_voice_active(value)
        except Exception:
            pass
        if value:
            self.ui.set_state("SPEAKING")
        else:
            self.ui.set_state("LISTENING")

    def speak_error(self, tool_name: str, error: str):
        short = str(error)[:120]
        self.ui.write_log(f"ERR: {tool_name} — {short}")
        self.ui.write_debug(f"{tool_name}: {short}", level="ERROR")
        self.ui.set_state("ERROR")

    @staticmethod
    def _clean_transcript_text(text: str) -> tuple[str, bool]:
        raw = str(text or "")
        had_noise = False
        if CONTROL_TOKEN_RE.search(raw):
            had_noise = True
            raw = CONTROL_TOKEN_RE.sub(" ", raw)
        cleaned = []
        for ch in raw:
            if ch in "\n\r\t" or ord(ch) >= 32:
                cleaned.append(ch)
            else:
                had_noise = True
        normalized = " ".join("".join(cleaned).split())
        return normalized.strip(), had_noise

    def _build_config(self) -> types.LiveConnectConfig:
        memory  = load_memory()
        mem_str = format_memory_for_prompt(memory)
        sys_p   = load_system_prompt()
        now     = datetime.datetime.now()
        time_ctx = f"[HAZIRKI VAXT]\n{now.strftime('%A, %d %B %Y — %H:%M')}\n\n"

        loc_ctx = format_location_context()
        speech_name = get_assistant_speech_name()
        identity = (
            "[KİMLİK — MƏCBURİ]\n"
            f"Sənin adın {speech_name}. İstifadəçi sənə başqa adla müraciət etsə, "
            f"nəzakətlə 'Mən {speech_name}-am' deyib düzəlt.\n"
            "İstifadəçi 'Salam', 'Hey' desə və ya birbaşa əmr versə cavab ver.\n"
            f"İlk salamlaşmada qısa şəkildə: 'Salam, mən {speech_name}' de.\n"
            "Bildiriş gəlmədikcə şəxs adı uydurma.\n\n"
        )

        parts = [identity, time_ctx]
        if loc_ctx:
            parts.append(loc_ctx)
        if mem_str:
            parts.append(mem_str + "\n\n")
        if self._resume_handle is None:
            # A fresh session remembers nothing; give it the last exchanges so
            # a restart does not lose the thread of the conversation.
            recent = self.history.prompt_context()
            if recent:
                parts.append(recent + "\n")
        parts.append(sys_p)

        tools: list = [{"function_declarations": TOOL_DECLARATIONS}]
        # Grounded web answers instead of opening browser tabs. Off by default:
        # on the free API tier its quota is zero and the session fails to open.
        if get_app_config_value("live_google_search", False):
            tools.insert(0, types.Tool(google_search=types.GoogleSearch()))

        return types.LiveConnectConfig(
            response_modalities=["AUDIO"],
            output_audio_transcription={},
            input_audio_transcription={},
            system_instruction="\n".join(parts),
            tools=tools,
            session_resumption=types.SessionResumptionConfig(handle=self._resume_handle),
            # Audio sessions are otherwise capped at ~15 minutes; a sliding
            # window keeps long conversations alive instead of dropping them.
            context_window_compression=types.ContextWindowCompressionConfig(
                sliding_window=types.SlidingWindow()),
            speech_config=types.SpeechConfig(
                # Biases recognition toward Azerbaijani; without it, accented
                # speech was transcribed as Turkish or German and answered in kind.
                language_code=str(get_app_config_value("speech_language", "az-AZ") or "az-AZ"),
                voice_config=types.VoiceConfig(
                    prebuilt_voice_config=types.PrebuiltVoiceConfig(
                        voice_name=str(get_app_config_value("voice", "Aoede") or "Aoede")
                    )
                )
            ),
        )

    async def _execute_tool(self, fc) -> types.FunctionResponse:
        """Dispatch one model tool call through the registry."""
        name = fc.name
        args = dict(fc.args or {})
        log.info("tool call: %s %s", name, _safe_args(args))

        tool = registry.get(name)
        task = Task(_task_title(name, args), list(tool.steps) if tool else [])
        self.current_task = task
        self.ui.set_task(task.snapshot())
        self.ui.set_state("THINKING")

        ctx = ToolContext(
            task=task,
            confirmations=self.confirmations,
            log=lambda m: self.ui.set_task(task.snapshot()),
            set_status=self.ui.set_state,
            ui=self.ui,
            reminders=self.reminders,
        )

        loop = asyncio.get_event_loop()
        # The budget includes the time a confirmation may wait for the user;
        # before, a click between the tool timeout and the confirmation timeout
        # ran an action the model had already been told had failed.
        timeout = (tool.timeout if tool else 60.0) + 15
        if tool is not None and tool.permission is not Permission.SAFE:
            timeout += CONFIRMATION_TIMEOUT
        try:
            result = await asyncio.wait_for(
                loop.run_in_executor(None, lambda: registry.execute(name, args, ctx)),
                timeout=timeout,
            )
        except asyncio.TimeoutError:
            self._abandon(task)
            result = ToolResult.failure(f"{name} vaxt aşımına uğradı.")
        except asyncio.CancelledError:
            # Session dropped mid-tool: stop the worker and close the card.
            self._abandon(task)
            raise
        finally:
            self.ui.set_task(task.snapshot())
            if self.current_task is task:
                self.current_task = None

        if result.ok:
            with self._speaking_lock:
                if not self._is_speaking:
                    self.ui.play_success_sfx()
            if not self.ui.muted:
                self.ui.set_state("LISTENING")
        else:
            self.ui.set_state("ERROR")
            self.ui.write_log(f"ERR: {name} — {result.message}")
            if result.detail:
                self.ui.write_debug(f"{name}: {result.detail}", level="ERROR")

        log.info("tool result: %s ok=%s %s", name, result.ok, result.message[:90])
        self._pending_frames.extend(result.data.get("camera_frames", []) if result.ok else [])

        # The model is told plainly whether the action succeeded, so it cannot
        # narrate success for something that failed.
        payload = {
            "success": result.ok,
            "result": result.message,
        }
        if result.detail:
            payload["detail"] = result.detail
        return types.FunctionResponse(id=fc.id, name=name, response=payload)

    def _abandon(self, task: Task) -> None:
        """Stop a tool we will no longer wait for: its worker thread sees the
        cancel at its next step, and a pending confirmation is answered "no"."""
        task.cancel()
        if self.confirmations.pending is not None:
            self.confirmations.resolve(False)

    async def _run_tool_calls(self, calls) -> None:
        """Runs beside the receive loop, so speech and the user's spoken
        "bəli"/"dayan" are processed while a tool waits or works."""
        responses = [await self._execute_tool(fc) for fc in calls]
        session = self.session
        if session is None:
            return
        await session.send_tool_response(function_responses=responses)
        if self._pending_frames:
            await self._send_camera_frames()

    def interrupt(self) -> None:
        """Esc / a spoken "dayan": stop the running task and silence the reply."""
        self.cancel_current_task()
        loop = self._loop
        if loop is not None:
            asyncio.run_coroutine_threadsafe(self._interrupt_audio(), loop)

    async def _send_realtime(self):
        while True:
            chunk = await self.out_queue.get()
            await self.session.send_realtime_input(
                audio=types.Blob(data=chunk, mime_type="audio/pcm;rate=16000"))

    def _queue_mic_chunk(self, chunk: bytes) -> None:
        """Never block the mic reader: a blocked reader overflows the device
        buffer and silently loses speech. On backlog, drop the oldest chunk."""
        if self.out_queue.full():
            try:
                self.out_queue.get_nowait()
            except asyncio.QueueEmpty:
                pass
        self.out_queue.put_nowait(chunk)

    # ── Audio devices ───────────────────────────────────────────────────────
    # Each PortAudio stream is opened, used and closed by ONE dedicated thread.
    # Before, reads/writes ran via asyncio.to_thread and the coroutine's
    # `finally` closed the stream on cancellation while the worker thread was
    # still inside stream.read() — a native use-after-close that killed the
    # process (exit 139) the first time a session dropped. A thread cannot be
    # cancelled, so it must own the stream's whole lifetime.

    @staticmethod
    def _report_failure(loop, failed, exc) -> None:
        def settle():
            if not failed.done():
                failed.set_exception(exc)
        try:
            loop.call_soon_threadsafe(settle)
        except RuntimeError:
            pass                                  # loop already closed

    def _deliver_mic(self, data: bytes) -> None:
        """Runs on the event loop for every 64 ms of microphone audio."""
        if self._paused or self.out_queue is None:
            return
        with self._speaking_lock:
            # Half duplex: without echo cancellation the model would hear (and
            # answer) its own voice from the speakers.
            closed = self._is_speaking or time.monotonic() < self._mic_open_at
        now = time.monotonic()
        if closed or self.ui.muted:
            # The 3.x Live models close a session that receives no input for
            # ~2 minutes ("client inactivity"). A short silence every 10 s keeps
            # it open; streaming silence continuously spent audio quota on nothing.
            if now - self._last_audio_sent < 10.0:
                return
            data = bytes(len(data))
        self._last_audio_sent = now
        self._queue_mic_chunk(data)

    async def _listen_audio(self):
        loop = asyncio.get_running_loop()
        stop = threading.Event()
        failed = loop.create_future()

        def reader():
            try:
                stream = pya.open(format=FORMAT, channels=CHANNELS, rate=SEND_SAMPLE_RATE,
                                  input=True, frames_per_buffer=CHUNK_SIZE)
            except Exception as exc:
                self._report_failure(loop, failed, exc)
                return
            try:
                while not stop.is_set():
                    data = stream.read(CHUNK_SIZE, exception_on_overflow=False)
                    try:
                        loop.call_soon_threadsafe(self._deliver_mic, data)
                    except RuntimeError:
                        break
            except Exception as exc:
                log.exception("microphone stream failed")
                self._report_failure(loop, failed, exc)
            finally:
                stream.close()

        thread = threading.Thread(target=reader, daemon=True, name="mira-mic")
        thread.start()
        try:
            await failed
        finally:
            stop.set()
            # Let the old stream close before a reconnect opens the next one.
            await asyncio.to_thread(thread.join, 1.0)

    async def _play_audio(self):
        loop = asyncio.get_running_loop()
        stop = threading.Event()
        failed = loop.create_future()
        q: queue.Queue = queue.Queue()

        def player():
            try:
                stream = pya.open(format=FORMAT, channels=CHANNELS, rate=RECV_SAMPLE_RATE,
                                  output=True, frames_per_buffer=OUTPUT_FRAMES_PER_BUFFER)
            except Exception as exc:
                self._report_failure(loop, failed, exc)
                return
            writer = PcmPlaybackWriter(stream)
            try:
                while not stop.is_set():
                    try:
                        item = q.get(timeout=0.1)
                    except queue.Empty:
                        continue
                    if item is _CLEAR:
                        writer.clear()
                        # A chunk taken just before the interrupt may have set
                        # "speaking" again; the clear marker settles it.
                        self.set_speaking(False)
                    elif item is None:                 # end of the model's turn
                        writer.end_turn()
                        self.set_speaking(False)
                    else:
                        if not self._is_speaking:
                            self.set_speaking(True)
                        writer.feed(item)
            except Exception as exc:
                log.exception("playback failed")
                self._report_failure(loop, failed, exc)
            finally:
                writer.clear()
                stream.close()
                self.set_speaking(False)

        self._playback_q = q
        thread = threading.Thread(target=player, daemon=True, name="mira-speaker")
        thread.start()
        try:
            await failed
        finally:
            self._playback_q = None
            stop.set()
            await asyncio.to_thread(thread.join, 1.0)

    async def _receive_audio(self):
        out_buf, in_buf = [], []
        output_noise = False
        output_noise_samples = []
        try:
            while True:
                async for response in self.session.receive():
                    if response.data and not self._drop_turn_audio:
                        self._play(response.data)

                    update = response.session_resumption_update
                    if update and update.resumable and update.new_handle:
                        self._resume_handle = update.new_handle
                    if response.go_away:
                        # The server is about to close the socket; reconnect
                        # now with the resume handle instead of erroring later.
                        log.info("server go_away (time left %s) — reconnecting",
                                 response.go_away.time_left)
                        raise ReconnectRequested()

                    if response.server_content:
                        sc = response.server_content

                        if sc.interrupted:
                            await self._interrupt_audio()

                        # Speaking state is driven by actual playback in
                        # _play_audio. Setting it here (as before) could leave
                        # it stuck on when a transcript arrived after the
                        # turn's audio — which kept the microphone closed.
                        if sc.output_transcription and sc.output_transcription.text:
                            raw_txt = sc.output_transcription.text.strip()
                            if raw_txt:
                                txt, had_noise = self._clean_transcript_text(raw_txt)
                                if had_noise:
                                    output_noise = True
                                    if len(output_noise_samples) < 4:
                                        output_noise_samples.append(raw_txt)
                                if txt:
                                    out_buf.append(txt)

                        if sc.input_transcription and sc.input_transcription.text:
                            txt = sc.input_transcription.text.strip()
                            if txt:
                                in_buf.append(txt)
                                self.ui.mark_user_activity(True)
                                # Cancel as soon as the word is heard, without
                                # waiting for the turn to complete — "dayan"
                                # has to stop a running task now, not later.
                                if language.is_cancel_phrase(txt):
                                    if self.cancel_current_task():
                                        self.ui.write_log("SYS: Tapşırıq ləğv edildi.")
                                        await self._interrupt_audio()

                        if sc.turn_complete:
                            # End-of-turn marker: SPEAKING → LISTENING once the
                            # queued audio has actually been played.
                            self._play(None)
                            self._drop_turn_audio = False

                            full_in = " ".join(in_buf).strip()
                            if full_in:
                                self.ui.write_log(f"Siz: {full_in}")
                                self.history.append("user", full_in)
                                self._handle_spoken_intent(full_in)
                            in_buf = []

                            full_out = " ".join(out_buf).strip()
                            if full_out:
                                self.ui.write_log(f"{get_assistant_display_name()}: {full_out}")
                                self.history.append("assistant", full_out)
                                if output_noise_samples:
                                    self.ui.write_debug(
                                        "Kısmen filtrelenen ses transcripti: " + " | ".join(output_noise_samples),
                                        level="WARN",
                                    )
                            elif output_noise:
                                self.ui.write_log("ERR: MIRA sesli yanıtını çözümlerken bir hata oluştu.")
                                if output_noise_samples:
                                    self.ui.write_debug(
                                        "Filtrelenen ham transcript: " + " | ".join(output_noise_samples),
                                        level="WARN",
                                    )
                                self.ui.set_state("ERROR")
                            out_buf = []
                            output_noise = False
                            output_noise_samples = []

                    if response.tool_call:
                        # Not awaited here: awaiting blocked this loop for the
                        # whole tool, so a confirmation could be neither asked
                        # aloud nor answered by voice.
                        job = asyncio.create_task(
                            self._run_tool_calls(response.tool_call.function_calls))
                        self._tool_tasks.add(job)
                        job.add_done_callback(self._tool_done)

        except ReconnectRequested:
            raise
        except Exception:
            log.exception("receive loop failed")
            raise
        finally:
            for job in list(self._tool_tasks):
                job.cancel()

    def _tool_done(self, job: asyncio.Task) -> None:
        self._tool_tasks.discard(job)
        if not job.cancelled() and job.exception() is not None:
            log.error("tool call failed", exc_info=job.exception())

    async def _send_camera_frames(self) -> None:
        """Show the model what the camera sees.

        Measured on gemini-3.8-live: frames sent while a tool call is pending,
        or a single frame, are not seen (the model answered "I can't see you"
        or, worse, invented a shirt). Three frames ~0.5 s apart sent after the
        tool response, followed by a short instruction, are reliably used.
        """
        frames, self._pending_frames = self._pending_frames, []
        for jpeg in frames:
            await self.session.send_realtime_input(
                video=types.Blob(data=jpeg, mime_type="image/jpeg"))
            await asyncio.sleep(0.5)
        await self.session.send_realtime_input(
            text="[SİSTEM: Kameranın son kadrları yuxarıdadır. İstifadəçinin sualına "
                 "bu kadrlara əsasən Azərbaycan dilində cavab ver.]")

    def _handle_spoken_intent(self, text: str) -> None:
        """React to wake and confirmation phrases in a completed utterance.

        Wake detection reads Gemini's own input transcription rather than
        opening a second microphone stream. Two PyAudio input streams on the
        same device is the kind of thing that works until it doesn't, and the
        transcript is already being produced.
        """
        if language.is_wake_phrase(text):
            self.ui.wake_up()
            return

        answer = language.confirmation_answer(text)
        if answer is not None and self.confirmations.pending is not None:
            self.confirmations.resolve(answer)
            self.ui.write_log(f"SYS: {'Təsdiqləndi' if answer else 'Ləğv edildi'}.")

    async def _watch_reconnect_signal(self):
        while True:
            await asyncio.sleep(0.45)
            current = str(get_app_config_value("voice", "Aoede") or "Aoede")
            if self._reconnect_requested or (
                self._connected_voice and current != self._connected_voice
            ):
                self._reconnect_requested = False
                raise ReconnectRequested()

    @staticmethod
    def _classify_failure(error: BaseException) -> tuple[str, str] | None:
        """Recognise failures whose cause the user can act on.

        Returns (short_reason, user_message) or None for a generic failure.
        Reporting an auth rejection as "no internet" sends the user to debug
        the wrong thing entirely.
        """
        text = f"{error}".lower()
        if "leaked" in text:
            return "leaked_key", (
                "API açarınız sızmış kimi bloklanıb. Google onu ləğv edib.\n"
                "Yeni açar yaradın: https://aistudio.google.com/apikey — "
                "sonra ⚙ Tənzimləmələrdən daxil edin."
            )
        if any(k in text for k in ("api key not valid", "api_key_invalid",
                                   "unauthenticated", "invalid api key")):
            return "invalid_key", (
                "API açarı etibarsızdır. ⚙ Tənzimləmələrdən düzgün açarı daxil edin."
            )
        if any(k in text for k in ("permission_denied", "403", "not enabled")):
            return "no_access", (
                "Bu API açarının Gemini Live-a icazəsi yoxdur. "
                "Google AI Studio-da açarı yoxlayın."
            )
        if any(k in text for k in ("quota", "resource_exhausted", "429")):
            return "quota", (
                "Gemini kvotası doldu. Bir müddət sonra yenidən cəhd edin."
            )
        if "inactivity" in text:
            return "idle", ""
        if any(k in text for k in ("getaddrinfo", "temporary failure in name",
                                   "network is unreachable", "connection refused",
                                   "name or service not known")):
            return "network", "İnternet bağlantısı yoxdur."
        return None

    async def run(self):
        client = None
        client_key = ""

        while True:
            # Duraklatılmışsa bağlanma, bekle
            if self._paused:
                await asyncio.sleep(1)
                continue

            api_key = get_api_key()
            if not api_key:
                self.ui.set_state("ERROR")
                await asyncio.sleep(1.5)
                continue

            # Rebuild the client whenever the key changes, so entering a new key
            # in settings takes effect without restarting the application.
            if client is None or api_key != client_key:
                client = genai.Client(api_key=api_key,
                                      http_options={"api_version": "v1alpha"})
                client_key = api_key
                log.info("Gemini client created for key %s", redact(api_key))

            retry_after = 0.0
            needs_key = False
            established = False
            try:
                log.info("connecting to Gemini Live")
                self.ui.set_state("THINKING")
                config = self._build_config()
                self._connected_voice = str(
                    get_app_config_value("voice", "Aoede") or "Aoede"
                )

                model = str(get_app_config_value("live_model", DEFAULT_LIVE_MODEL)
                            or DEFAULT_LIVE_MODEL)
                resumed = self._resume_handle is not None
                async with (
                    client.aio.live.connect(model=model, config=config) as session,
                    asyncio.TaskGroup() as tg,
                ):
                    self.session        = session
                    self._loop          = asyncio.get_event_loop()
                    self.out_queue      = asyncio.Queue(maxsize=50)   # ~3 s of audio
                    self._reconnect_requested = False
                    established = True

                    log.info("connected to %s%s", model, " (resumed)" if resumed else "")
                    self.ui.set_state("LISTENING")
                    if not resumed:
                        self.ui.write_log(
                            f"SYS: {get_assistant_display_name()} hazırdır. "
                            f"'{get_assistant_speech_name()}' deyin və ya yazın."
                        )
                        self._send_identity_bootstrap()
                    self.flush_pending_alerts()
                    # Cleared in the finally below: alerts and typed text that
                    # arrive during a reconnect must queue, not go to a dead socket.

                    tg.create_task(self._send_realtime())
                    tg.create_task(self._listen_audio())
                    tg.create_task(self._receive_audio())
                    tg.create_task(self._play_audio())
                    tg.create_task(self._watch_reconnect_signal())

            # asyncio.TaskGroup re-raises whatever its children raise wrapped in
            # an ExceptionGroup, so a plain `except ReconnectRequested` never
            # matched and every voice change surfaced to the user as a dropped
            # connection. except* unwraps the group.
            #
            # `continue` is not permitted inside an except* block, so the
            # backoff is recorded here and applied after the handler.
            except* ReconnectRequested:
                log.info("voice/config changed — reconnecting")
                self.set_speaking(False)
                retry_after = 0.4
            except* Exception as group:
                first = group.exceptions[0] if group.exceptions else group
                self.set_speaking(False)
                self.ui.set_state("ERROR")

                # A dropped socket (keepalive timeout, network blip) resumes the
                # same conversation. Only a failure to connect at all — e.g. an
                # expired resume handle — falls back to a fresh session, since
                # that would otherwise fail the same way on every retry.
                if not established:
                    self._resume_handle = None
                classified = self._classify_failure(first)
                if classified is None:
                    log.error("live session ended: %s", first, exc_info=first)
                    self.ui.write_log(f"ERR: Bağlantı kəsildi — {first}")
                    retry_after = 3.0
                else:
                    reason, message = classified
                    if reason == "idle":
                        log.info("idle session closed by server — reconnecting")
                        self.ui.set_state("LISTENING")
                        retry_after = 0.5
                    else:
                        log.error("live session ended (%s): %s", reason, first)
                        self.ui.write_log(f"ERR: {message}")
                    if reason in ("leaked_key", "invalid_key", "no_access"):
                        # Retrying a rejected key just spams the API and floods
                        # the log with an error the user cannot fix by waiting.
                        # Wait for the key itself to change instead.
                        needs_key = True
                    elif reason != "idle":
                        retry_after = 10.0 if reason == "quota" else 5.0

            # The socket is gone whichever way the block ended.
            self.session = None

            if needs_key:
                needs_key = False
                self.ui.prompt_for_api_key()
                await self._wait_for_new_key(client_key)
                continue

            if retry_after:
                await asyncio.sleep(retry_after)

    async def _wait_for_new_key(self, rejected_key: str) -> None:
        """Idle until the user supplies a different API key."""
        log.info("waiting for a new API key")
        while True:
            await asyncio.sleep(1.0)
            if self._paused:
                continue
            current = get_api_key()
            if current and current != rejected_key:
                log.info("new API key detected — reconnecting")
                self.ui.write_log("SYS: Yeni açar tapıldı, yenidən bağlanıram...")
                return


def _enqueue_alert(item: tuple[str, ...]):
    with _PENDING_LOCK:
        if len(_PENDING_ALERTS) > 24:
            _PENDING_ALERTS.pop(0)
        _PENDING_ALERTS.append(item)


def main():
    # DPI awareness must be set before any window exists, or every screen
    # coordinate the agent computes will be wrong on a scaled display.
    mode = computer.ensure_ready()
    log.info("DPI awareness: %s (scale %.2f)", mode, computer.desktop.get_scale_factor())

    if os.environ.get("MIRA_DEBUG", "").strip() in ("1", "true", "yes"):
        logging.getLogger().setLevel(logging.DEBUG)
        try:
            from services.hand_control import log_startup_diagnostics
            from services.mira_camera import log_camera_startup

            log_startup_diagnostics()
            log_camera_startup()
        except Exception:
            log.exception("diagnostics failed")

    ui = MiraUI()
    from services.history import History

    history = History(enabled=bool(get_app_config_value("save_history", True)))
    ui.show_history(history.recent(20))
    mira_ref: dict[str, MiraLive | None] = {"live": None}

    def on_whatsapp_incoming(sender: str, preview: str):
        live = mira_ref.get("live")
        if live and live.session:
            live.notify_whatsapp_incoming(sender, preview)
        else:
            ui.announce_whatsapp_incoming(sender, preview)
            _enqueue_alert(("whatsapp", sender, preview))

    def on_generic_notification(app: str, title: str, body: str):
        live = mira_ref.get("live")
        if live and live.session:
            live.notify_system_notification(app, title, body)
        else:
            ui.announce_notification(app, title, body)
            _enqueue_alert(("generic", app, title, body))

    def on_notification_status(message: str):
        if message:
            ui.root.after(0, lambda m=message: ui.write_log(f"SYS: {m}"))

    start_notification_hub(
        on_whatsapp=on_whatsapp_incoming,
        on_generic=on_generic_notification,
        on_status=on_notification_status,
    )

    def runner():
        ui.wait_for_api_key()
        mira = MiraLive(ui, history)
        mira_ref["live"] = mira
        try:
            asyncio.run(mira.run())
        except KeyboardInterrupt:
            log.info("shutting down")

    threading.Thread(target=runner, daemon=True, name="mira-live").start()

    # No separate wake listener: wake phrases are detected from Gemini's input
    # transcription in _handle_spoken_intent, so only one microphone stream is
    # ever open.
    log.info("wake phrases: %s", ", ".join(language.WAKE_PHRASES[:6]))

    ui.root.mainloop()


if __name__ == "__main__":
    main()
