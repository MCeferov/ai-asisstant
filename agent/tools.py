"""Tool definitions — the complete surface the model can act through.

Every tool lands here, declared once with its permission level, so the answer
to "what can this assistant actually do, and what does it ask before doing?"
is a single readable file rather than an if/elif chain.

Existing action modules (weather, sys_info, memory, browser, media, screen
vision, YouTube) are wrapped, not rewritten — they work.
"""

from __future__ import annotations

import computer as C
from agent.registry import ToolContext, ToolResult, registry
from agent.task import Permission

# Reused, unchanged behaviour
from actions.browser import browser_control
from actions.media import play_media
from actions.screen_vision import analyze_screen
from actions.shell import describe_allowed_commands, shell_run
from actions.sys_info import sys_info
from actions.weather import get_weather_summary
from actions.youtube_stats import get_youtube_channel_report
from integrations import messaging, steam
from memory.memory_manager import delete_memory, update_memory


def _str(args: dict, key: str, default: str = "") -> str:
    return str(args.get(key, default) or default).strip()


def _int(args: dict, key: str, default: int) -> int:
    value = args.get(key)
    if value is None or value == "":
        return default
    try:
        return int(value)          # 0 is a value ("səsi 0 et"), not "missing"
    except (TypeError, ValueError):
        return default


# ── Applications ─────────────────────────────────────────────────────────────

@registry.tool(
    name="open_app",
    description=(
        "Windows-da tətbiq açır və həqiqətən açıldığını yoxlayır. "
        "WhatsApp, Discord, Steam, Chrome, Spotify, Explorer və s."
    ),
    parameters={
        "type": "object",
        "properties": {"app_name": {"type": "string", "description": "Tətbiqin adı"}},
        "required": ["app_name"],
    },
    permission=Permission.SAFE,
    steps=("Tətbiq açılır", "Pəncərə gözlənilir"),
)
def _open_app(args: dict, ctx: ToolContext) -> ToolResult:
    name = _str(args, "app_name")
    if not name:
        return ToolResult.failure("Hansı tətbiqin açılacağı bildirilmədi.")
    ctx.step("Tətbiq açılır", name)
    result = C.open_application(name)
    ctx.done("Tətbiq açılır", ok=result.ok)
    ctx.done("Pəncərə gözlənilir", ok=result.ok)
    return ToolResult(result.ok, result.message, result.detail, result.data)


@registry.tool(
    name="close_app",
    description="Açıq tətbiqi bağlayır və bağlandığını yoxlayır.",
    parameters={
        "type": "object",
        "properties": {
            "app_name": {"type": "string"},
            "force": {"type": "boolean", "description": "Cavab vermirsə məcburi bağla"},
        },
        "required": ["app_name"],
    },
    permission=Permission.SENSITIVE,
    confirm_summary=lambda a: f"{_str(a, 'app_name')} bağlansın?",
)
def _close_app(args: dict, ctx: ToolContext) -> ToolResult:
    result = C.close_application(_str(args, "app_name"), force=bool(args.get("force")))
    return ToolResult(result.ok, result.message, result.detail)


@registry.tool(
    name="focus_app",
    rate_limit=(3, 20.0),
    description="Artıq açıq olan tətbiqi önə gətirir.",
    parameters={
        "type": "object",
        "properties": {"app_name": {"type": "string"}},
        "required": ["app_name"],
    },
)
def _focus_app(args: dict, ctx: ToolContext) -> ToolResult:
    result = C.focus_application(_str(args, "app_name"))
    return ToolResult(result.ok, result.message, result.detail)


@registry.tool(
    name="list_open_apps",
    description="Hazırda açıq olan pəncərələri sadalayır.",
    parameters={"type": "object", "properties": {}},
)
def _list_apps(args: dict, ctx: ToolContext) -> ToolResult:
    windows = C.list_running_applications()
    if not windows:
        return ToolResult.failure("Açıq pəncərə tapılmadı.")
    body = "\n".join(f"• {w.title[:70]}" for w in windows)
    return ToolResult.success(f"Açıq tətbiqlər:\n{body}")


# ── Messaging ────────────────────────────────────────────────────────────────

def _chat_app_in_front() -> str:
    """Display name of WhatsApp/Discord if it is the active window, else ""."""
    win = C.get_active_window()
    if win is None:
        return ""
    for key in messaging.APPS:
        spec = C.resolve_app(key)
        if spec and win.process.casefold() in {p.casefold() for p in spec.processes}:
            return spec.display
    return ""


def _refuse_raw_send(app: str) -> ToolResult:
    # Enter in a chat composer sends a message. Doing that through generic
    # typing skips the recipient check, the confirmation rule and the "was it
    # really sent" check — which is exactly what happened in a live session
    # when send_message failed and the model improvised.
    return ToolResult.failure(
        f"{app} aktivdir: Enter mesaj göndərər. Mesaj göndərmək yalnız send_message ilə olar.",
        "send_message alınmırsa istifadəçiyə alınmadığını de; özün yazıb göndərmə.",
    )


@registry.tool(
    name="send_message",
    description=(
        "WhatsApp və ya Discord vasitəsilə mesaj göndərir. Söhbəti açır, mesajı yazır, "
        "göndərir və göndərildiyini EKRANDAN yoxlayır. Yalnız təsdiqlənəndə uğur bildirir."
    ),
    parameters={
        "type": "object",
        "properties": {
            "app": {"type": "string", "enum": ["whatsapp", "discord"]},
            "recipient": {"type": "string", "description": "Şəxsin və ya kanalın adı"},
            "message": {"type": "string"},
            "user_authorized": {
                "type": "boolean",
                "description": (
                    "İstifadəçi ƏMRİN ÖZÜNDƏ göndərməyi açıq şəkildə istəyibsə true "
                    "('göndər', 'yaz ki...', 'yolla'). Bu halda əlavə təsdiq "
                    "istənilmir. Əmin deyilsənsə false qoy."
                ),
            },
        },
        "required": ["app", "recipient", "message"],
    },
    permission=Permission.SENSITIVE,
    # The user already said "send it"; asking again is friction, not safety.
    preauthorized=lambda a: bool(a.get("user_authorized")),
    confirm_summary=lambda a: (
        f"{_str(a, 'recipient')} adlı şəxsə {_str(a, 'app').title()}-dən "
        f"bu mesaj göndərilsin?\n\n„{_str(a, 'message')}“"
    ),
    timeout=120.0,
    steps=("Tətbiq açılır", "Şəxs axtarılır", "Söhbət təsdiqlənir",
           "Mesaj yazılır", "Göndərilir"),
)
def _send_message(args: dict, ctx: ToolContext) -> ToolResult:
    return messaging.send_message(
        _str(args, "app", "whatsapp").lower(),
        _str(args, "recipient"),
        _str(args, "message"),
        ctx,
    )


@registry.tool(
    name="open_chat",
    description="WhatsApp və ya Discord-da müəyyən söhbəti/kanalı açır.",
    parameters={
        "type": "object",
        "properties": {
            "app": {"type": "string", "enum": ["whatsapp", "discord"]},
            "recipient": {"type": "string"},
        },
        "required": ["app", "recipient"],
    },
    timeout=90.0,
    steps=("Tətbiq açılır", "Şəxs axtarılır", "Söhbət təsdiqlənir"),
)
def _open_chat(args: dict, ctx: ToolContext) -> ToolResult:
    return messaging.open_chat(
        _str(args, "app", "whatsapp").lower(), _str(args, "recipient"), ctx
    )


@registry.tool(
    name="get_whatsapp_inbox",
    description=(
        "Son gələn WhatsApp mesajlarını Windows bildiriş tarixçəsindən oxuyur. "
        "'Kimdən mesaj gəlib?' kimi suallar üçün read_messages-dən daha etibarlıdır, "
        "çünki WhatsApp-ı açmağa ehtiyac yoxdur."
    ),
    parameters={
        "type": "object",
        "properties": {
            "limit": {"type": "integer", "description": "Neçə mesaj (default 10)"},
            "within_minutes": {"type": "integer", "description": "Son neçə dəqiqə (default 180)"},
        },
    },
    timeout=45.0,
)
def _whatsapp_inbox(args: dict, ctx: ToolContext) -> ToolResult:
    from actions.whatsapp_inbox import get_whatsapp_inbox

    report = get_whatsapp_inbox(_int(args, "limit", 10), _int(args, "within_minutes", 180))
    if not report or "yok" in report.lower() or "yoxdur" in report.lower():
        return ToolResult.success(report or "Yeni mesaj yoxdur.")
    return ToolResult.success(report)


@registry.tool(
    name="read_messages",
    description=(
        "WhatsApp və ya Discord-da ekranda görünən son mesajları oxuyur. "
        "recipient verilsə əvvəlcə həmin söhbəti açır."
    ),
    parameters={
        "type": "object",
        "properties": {
            "app": {"type": "string", "enum": ["whatsapp", "discord"]},
            "recipient": {"type": "string", "description": "İstəyə bağlı"},
            "limit": {"type": "integer", "description": "Neçə sətir (default 12)"},
        },
        "required": ["app"],
    },
    timeout=90.0,
)
def _read_messages(args: dict, ctx: ToolContext) -> ToolResult:
    return messaging.read_messages(
        _str(args, "app", "whatsapp").lower(),
        _int(args, "limit", 12),
        ctx,
        _str(args, "recipient"),
    )


# ── Steam ────────────────────────────────────────────────────────────────────

@registry.tool(
    name="steam_list_games",
    description="Steam kitabxanasındakı quraşdırılmış oyunları sadalayır.",
    parameters={"type": "object", "properties": {"limit": {"type": "integer"}}},
)
def _steam_list(args: dict, ctx: ToolContext) -> ToolResult:
    return steam.list_games(ctx, _int(args, "limit", 30))


@registry.tool(
    name="steam_launch_game",
    description="Steam oyununu başladır və işə düşdüyünü yoxlayır. Ad qısaldıla bilər (CS2).",
    parameters={
        "type": "object",
        "properties": {"game": {"type": "string"}},
        "required": ["game"],
    },
    timeout=120.0,
    steps=("Oyun tapılır", "Oyun başladılır"),
)
def _steam_launch(args: dict, ctx: ToolContext) -> ToolResult:
    return steam.launch_game(_str(args, "game"), ctx)


@registry.tool(
    name="steam_install_game",
    description="Steam-də oyunun yüklənməsini başladır.",
    parameters={
        "type": "object",
        "properties": {"game": {"type": "string"}},
        "required": ["game"],
    },
    permission=Permission.SENSITIVE,
    confirm_summary=lambda a: f"Steam-dən '{_str(a, 'game')}' yüklənsin?",
    timeout=90.0,
)
def _steam_install(args: dict, ctx: ToolContext) -> ToolResult:
    return steam.install_game(_str(args, "game"), ctx)


@registry.tool(
    name="steam_uninstall_game",
    description="Steam oyununu silir. Həmişə istifadəçi təsdiqi tələb olunur.",
    parameters={
        "type": "object",
        "properties": {"game": {"type": "string"}},
        "required": ["game"],
    },
    permission=Permission.DESTRUCTIVE,
    confirm_summary=lambda a: (
        f"DİQQƏT: '{_str(a, 'game')}' oyunu kompüterdən SİLİNSİN?\n"
        f"Bu əməliyyat oyun fayllarını silir."
    ),
    timeout=120.0,
)
def _steam_uninstall(args: dict, ctx: ToolContext) -> ToolResult:
    return steam.uninstall_game(_str(args, "game"), ctx)


# ── Screen / system ──────────────────────────────────────────────────────────

@registry.tool(
    name="read_screen",
    rate_limit=(3, 30.0),
    description=(
        "Ekranda yazılanları oxuyur (offline OCR). Aktiv pəncərəni və ya bütün ekranı. "
        "Şəkil təsviri lazımdırsa analyze_screen istifadə et."
    ),
    parameters={
        "type": "object",
        "properties": {
            "target": {"type": "string", "enum": ["active_window", "screen"]},
        },
    },
)
def _read_screen(args: dict, ctx: ToolContext) -> ToolResult:
    target = _str(args, "target", "active_window")
    region = None
    if target == "active_window":
        win = C.get_active_window()
        if win is not None:
            region = (win.rect[0], win.rect[1], win.width, win.height)
    text = C.read_screen_text(region)
    if not text.strip():
        return ToolResult.failure("Ekranda mətn tapılmadı.")
    return ToolResult.success(text[:3000])


@registry.tool(
    name="describe_screen",
    description=(
        "Ekranda GÖRÜNƏN bütün elementləri sadalayır (düymələr, adlar, yazılar). "
        "Nəyə klikləyə biləcəyini bilmək üçün ƏVVƏLCƏ bunu çağır. "
        "Tanımadığın bir pəncərə ilə qarşılaşanda ilk addım budur."
    ),
    parameters={
        "type": "object",
        "properties": {
            "app": {"type": "string", "description": "Tətbiq adı (boş = aktiv pəncərə)"},
        },
    },
    timeout=45.0,
)
def _describe_screen(args: dict, ctx: ToolContext) -> ToolResult:
    hwnd = None
    app = _str(args, "app")
    if app:
        spec = C.resolve_app(app)
        win = C.app_window(spec) if spec else None
        if win is None:
            return ToolResult.failure(f"{app} pəncərəsi tapılmadı.")
        hwnd = win.hwnd
    labels = C.describe_screen(hwnd)
    if not labels:
        return ToolResult.failure("Ekranda oxunacaq element tapılmadı.")
    return ToolResult.success(
        "Ekranda görünənlər:\n" + "\n".join(f"• {t}" for t in labels),
        f"{len(labels)} element",
    )


@registry.tool(
    name="click_on_screen",
    description=(
        "Ekranda gördüyün mətnə və ya düyməyə klikləyir. Hesab adı, düymə, menyu — "
        "nə görünürsə. Əvvəlcə describe_screen ilə nə olduğunu gör, sonra buna klik et. "
        "Tapılmasa dürüst şəkildə tapılmadığını bildirir."
    ),
    parameters={
        "type": "object",
        "properties": {
            "text": {"type": "string", "description": "Klikləniləcək yazı"},
            "app": {"type": "string", "description": "Tətbiq adı (boş = aktiv pəncərə)"},
            "double": {"type": "boolean", "description": "İki dəfə klik"},
        },
        "required": ["text"],
    },
    timeout=45.0,
)
def _click_on_screen(args: dict, ctx: ToolContext) -> ToolResult:
    hwnd = None
    app = _str(args, "app")
    if app:
        spec = C.resolve_app(app)
        win = C.app_window(spec) if spec else None
        if win is None:
            return ToolResult.failure(f"{app} pəncərəsi tapılmadı.")
        hwnd = win.hwnd
    result = C.click_element(_str(args, "text"), hwnd=hwnd,
                             double=bool(args.get("double")))
    return ToolResult(result.ok, result.message, result.detail)


@registry.tool(
    name="type_text",
    description=(
        "Aktiv sahəyə mətn yazır (Azərbaycan hərfləri dəstəklənir). "
        "Əvvəlcə yazı sahəsinə click_on_screen ilə klikləmək lazım ola bilər."
    ),
    parameters={
        "type": "object",
        "properties": {
            "text": {"type": "string"},
            "clear_first": {"type": "boolean", "description": "Əvvəlki mətni sil"},
            "press_enter": {"type": "boolean", "description": "Sonda Enter bas"},
        },
        "required": ["text"],
    },
)
def _type_text(args: dict, ctx: ToolContext) -> ToolResult:
    text = _str(args, "text")
    if not text:
        return ToolResult.failure("Yazılacaq mətn boşdur.")
    chat = _chat_app_in_front()
    if chat and (args.get("press_enter") or "\n" in text):
        return _refuse_raw_send(chat)
    if args.get("clear_first"):
        C.clear_field()
    C.type_text(text)
    if args.get("press_enter"):
        C.press_key("enter")
    return ToolResult.success(f"Yazdım: {text[:60]}")


@registry.tool(
    name="press_key",
    description=(
        "Klaviatura düyməsi basır: enter, esc, tab, up, down, left, right, "
        "backspace, delete, f1-f12. Kombinasiya üçün 'ctrl+a' formatında yaz."
    ),
    parameters={
        "type": "object",
        "properties": {"key": {"type": "string"}},
        "required": ["key"],
    },
)
def _press_key(args: dict, ctx: ToolContext) -> ToolResult:
    key = _str(args, "key").lower()
    if not key:
        return ToolResult.failure("Düymə bildirilmədi.")
    chat = _chat_app_in_front()
    if chat and key.replace(" ", "") in ("enter", "return", "ctrl+enter"):
        return _refuse_raw_send(chat)
    if "+" in key:
        parts = [p.strip() for p in key.split("+") if p.strip()]
        if C.hotkey(*parts):
            return ToolResult.success(f"{key} basıldı.")
        return ToolResult.failure(f"'{key}' tanınmadı.")
    if C.press_key(key):
        return ToolResult.success(f"{key} basıldı.")
    return ToolResult.failure(f"'{key}' tanınmadı.")


@registry.tool(
    name="analyze_screen",
    rate_limit=(2, 30.0),
    description="Ekranın görüntüsünü AI ilə təhlil edir (şəkil, qrafik, düzən haqqında sual).",
    parameters={
        "type": "object",
        "properties": {
            "query": {"type": "string"},
            "target": {"type": "string", "enum": ["active_window", "screen"]},
        },
        "required": ["query"],
    },
    timeout=60.0,
)
def _analyze_screen(args: dict, ctx: ToolContext) -> ToolResult:
    text = analyze_screen(_str(args, "query", "Ekranda nə var?"),
                          _str(args, "target", "active_window"))
    return ToolResult.success(text or "Ekran analizi tamamlandı.")


@registry.tool(
    name="sys_info",
    description="Batareya, CPU, RAM, disk, şəbəkə, saat və tarix məlumatı.",
    parameters={
        "type": "object",
        "properties": {"query": {"type": "string"}},
    },
)
def _sys_info(args: dict, ctx: ToolContext) -> ToolResult:
    return ToolResult.success(sys_info(_str(args, "query", "all")) or "Məlumat alındı.")


@registry.tool(
    name="get_weather",
    description="Hava proqnozu. Yer verilməsə istifadəçinin şəhəri götürülür.",
    parameters={
        "type": "object",
        "properties": {"location": {"type": "string"}},
    },
)
def _weather(args: dict, ctx: ToolContext) -> ToolResult:
    return ToolResult.success(get_weather_summary(_str(args, "location") or None)
                              or "Hava məlumatı alındı.")


@registry.tool(
    name="run_system_command",
    description=(
        "İcazə verilmiş diaqnostika əmrini işlədir (ipconfig, ping, tasklist, "
        "systeminfo, whoami, hostname, netstat, nslookup, getmac, where, ver). "
        "Başqa əmrlər rədd edilir."
    ),
    parameters={
        "type": "object",
        "properties": {"command": {"type": "string"}},
        "required": ["command"],
    },
    permission=Permission.SENSITIVE,
    confirm_summary=lambda a: f"Bu əmr işlədilsin?\n\n{_str(a, 'command')}",
)
def _run_command(args: dict, ctx: ToolContext) -> ToolResult:
    command = _str(args, "command")
    output = shell_run(command)
    if output.startswith("Guvenlik:"):
        return ToolResult.failure(output, describe_allowed_commands())
    return ToolResult.success(output)


# ── Web / media ──────────────────────────────────────────────────────────────

@registry.tool(
    name="browser_control",
    rate_limit=(2, 30.0),
    description="Brauzerdə URL açır, Google-da axtarır və ya YouTube videosu oynadır.",
    parameters={
        "type": "object",
        "properties": {
            "action": {"type": "string", "enum": ["open_url", "search", "play_youtube"]},
            "url": {"type": "string"},
            "query": {"type": "string"},
        },
        "required": ["action"],
    },
    timeout=45.0,
)
def _browser(args: dict, ctx: ToolContext) -> ToolResult:
    return ToolResult.success(
        browser_control(_str(args, "action"), _str(args, "url") or None,
                        _str(args, "query") or None) or "Brauzer əmri icra edildi."
    )


@registry.tool(
    name="play_media",
    rate_limit=(2, 20.0),
    description="Spotify və ya YouTube-da mahnı/video oynadır.",
    parameters={
        "type": "object",
        "properties": {
            "query": {"type": "string"},
            "provider": {"type": "string", "enum": ["auto", "spotify", "youtube"]},
        },
        "required": ["query"],
    },
    timeout=45.0,
)
def _play_media(args: dict, ctx: ToolContext) -> ToolResult:
    return ToolResult.success(
        play_media(_str(args, "query"), _str(args, "provider", "auto"), True)
        or "Media başladıldı."
    )


@registry.tool(
    name="get_youtube_channel_report",
    description="İstifadəçinin YouTube kanalı üzrə statistika hesabatı.",
    parameters={
        "type": "object",
        "properties": {
            "query": {"type": "string"},
            "handle": {"type": "string"},
            "video_limit": {"type": "integer"},
        },
    },
    timeout=45.0,
)
def _youtube(args: dict, ctx: ToolContext) -> ToolResult:
    return ToolResult.success(
        get_youtube_channel_report(_str(args, "query", "overview"),
                                   _str(args, "handle"), _int(args, "video_limit", 6))
        or "Hesabat alındı."
    )


# Windows changes the master volume by 2 % per volume key press.
VOLUME_STEP = 2

MEDIA_ACTIONS = {
    "play_pause": "media_play_pause", "next": "media_next", "previous": "media_prev",
    "stop": "media_stop", "mute": "volume_mute",
}


@registry.tool(
    name="media_control",
    description=(
        "Musiqi/video və səs idarəsi (Spotify, YouTube və s. hamısında işləyir): "
        "play_pause (dayandır/davam), next, previous, stop, mute (səssiz/geri), "
        "volume_up / volume_down (amount = faiz, default 10), set_volume (level = 0–100). "
        "'Musiqini dayandır', 'növbəti mahnı', 'səsi artır', 'səsi 30 et' kimi istəklər üçün."
    ),
    parameters={
        "type": "object",
        "properties": {
            "action": {"type": "string", "enum": [
                "play_pause", "next", "previous", "stop", "mute",
                "volume_up", "volume_down", "set_volume"]},
            "amount": {"type": "integer", "description": "volume_up/down üçün faiz"},
            "level": {"type": "integer", "description": "set_volume üçün 0–100"},
        },
        "required": ["action"],
    },
    rate_limit=(12, 10.0),
)
def _media_control(args: dict, ctx: ToolContext) -> ToolResult:
    action = _str(args, "action")
    if action in MEDIA_ACTIONS:
        C.press_key(MEDIA_ACTIONS[action])
        said = {"play_pause": "Oynatma dayandırıldı / davam etdirildi.", "next": "Növbəti.",
                "previous": "Əvvəlki.", "stop": "Dayandırıldı.", "mute": "Səs açıldı / bağlandı."}
        return ToolResult.success(said[action])
    if action in ("volume_up", "volume_down"):
        amount = max(VOLUME_STEP, min(100, _int(args, "amount", 10)))
        C.press_key(action, presses=amount // VOLUME_STEP)
        return ToolResult.success(f"Səs {amount}% {'artırıldı' if action == 'volume_up' else 'azaldıldı'}.")
    if action == "set_volume":
        level = _int(args, "level", -1)
        if not 0 <= level <= 100:
            return ToolResult.failure("Səs səviyyəsi 0 ilə 100 arasında olmalıdır.")
        # No volume-reading API without a new dependency: go to 0, then up to
        # the target. Exact, because each press is a fixed 2 % step.
        C.press_key("volume_down", presses=100 // VOLUME_STEP)
        if level:
            C.press_key("volume_up", presses=round(level / VOLUME_STEP))
        return ToolResult.success(f"Səs {level}% edildi.")
    return ToolResult.failure(f"Naməlum əmr: {action}")


# ── Reminders ────────────────────────────────────────────────────────────────

def _reminders(ctx: ToolContext):
    return ctx.reminders


@registry.tool(
    name="set_reminder",
    description=(
        "Xatırlatma və ya taymer qurur. Ya in_minutes ('10 dəqiqədən sonra', 'yarım saata' = 30), "
        "ya da at ('18:30', 'saat 8-də' = '08:00' və ya '20:00' — kontekstə görə) ver. "
        "Vaxtı çatanda MIRA səslə xatırladır. Proqram bağlı olsa, açılanda deyir."
    ),
    parameters={
        "type": "object",
        "properties": {
            "text": {"type": "string", "description": "Nəyi xatırlatmaq"},
            "in_minutes": {"type": "number"},
            "at": {"type": "string", "description": "HH:MM (24 saat)"},
        },
        "required": ["text"],
    },
)
def _set_reminder(args: dict, ctx: ToolContext) -> ToolResult:
    from services.reminders import describe, due_time

    service = _reminders(ctx)
    if service is None:
        return ToolResult.failure("Xatırlatma xidməti əlçatan deyil.")
    minutes = args.get("in_minutes")
    at = _str(args, "at")
    if minutes in (None, "") and not at:
        return ToolResult.failure("Nə vaxt xatırladım? Dəqiqə və ya saat lazımdır.")
    try:
        due = due_time(in_minutes=float(minutes) if minutes not in (None, "") else None, at=at)
        reminder = service.add(_str(args, "text"), due)
    except (TypeError, ValueError) as exc:
        return ToolResult.failure(str(exc))
    return ToolResult.success(f"Xatırlatma quruldu: {describe(reminder.due)} — {reminder.text}.")


@registry.tool(
    name="list_reminders",
    description="Qurulmuş xatırlatmaları sadalayır.",
    parameters={"type": "object", "properties": {}},
)
def _list_reminders(args: dict, ctx: ToolContext) -> ToolResult:
    from services.reminders import describe

    service = _reminders(ctx)
    items = service.pending() if service is not None else []
    if not items:
        return ToolResult.success("Heç bir xatırlatma yoxdur.")
    return ToolResult.success("Xatırlatmalar:\n" + "\n".join(
        f"• {describe(r.due)} — {r.text}" for r in items))


@registry.tool(
    name="cancel_reminder",
    description="Xatırlatmanı ləğv edir: mətnin bir hissəsi ilə və ya 'all' (hamısı).",
    parameters={
        "type": "object",
        "properties": {"query": {"type": "string"}},
        "required": ["query"],
    },
)
def _cancel_reminder(args: dict, ctx: ToolContext) -> ToolResult:
    service = _reminders(ctx)
    if service is None:
        return ToolResult.failure("Xatırlatma xidməti əlçatan deyil.")
    gone = service.cancel(_str(args, "query"))
    if not gone:
        return ToolResult.failure("Belə xatırlatma tapılmadı.")
    return ToolResult.success("Ləğv edildi: " + "; ".join(r.text for r in gone))


# ── Memory ───────────────────────────────────────────────────────────────────

@registry.tool(
    name="save_memory",
    description="İstifadəçi haqqında davamlı faktı yadda saxlayır.",
    parameters={
        "type": "object",
        "properties": {
            "category": {"type": "string"},
            "key": {"type": "string"},
            "value": {"type": "string"},
        },
        "required": ["key", "value"],
    },
)
def _save_memory(args: dict, ctx: ToolContext) -> ToolResult:
    category = _str(args, "category", "notes")
    key, value = _str(args, "key"), _str(args, "value")
    if not key or not value:
        return ToolResult.failure("Yadda saxlamaq üçün açar və dəyər lazımdır.")
    update_memory({category: {key: {"value": value}}})
    return ToolResult.success("Yadda saxladım.")


@registry.tool(
    name="delete_memory",
    description="Yaddaşdan qeydi silir.",
    parameters={
        "type": "object",
        "properties": {
            "category": {"type": "string"},
            "key": {"type": "string"},
            "match_text": {"type": "string"},
        },
    },
    permission=Permission.SENSITIVE,
    confirm_summary=lambda a: (
        f"Yaddaşdan silinsin: {_str(a, 'key') or _str(a, 'match_text')}?"
    ),
)
def _delete_memory(args: dict, ctx: ToolContext) -> ToolResult:
    return ToolResult.success(
        delete_memory(_str(args, "category"), _str(args, "key"), _str(args, "match_text"))
    )


@registry.tool(
    name="clear_history",
    description="Saxlanılmış söhbət tarixçəsini silir (yaddaşdakı faktlara toxunmur).",
    parameters={"type": "object", "properties": {}},
    permission=Permission.SENSITIVE,
    confirm_summary=lambda a: "Söhbət tarixçəsi silinsin?",
)
def _clear_history(args: dict, ctx: ToolContext) -> ToolResult:
    from services.history import History

    History().clear()
    return ToolResult.success("Söhbət tarixçəsi silindi.")


# ── UI ───────────────────────────────────────────────────────────────────────

def _ui_call(ctx: ToolContext, method: str) -> ToolResult:
    ui = ctx.ui
    if ui is None or not hasattr(ui, method):
        return ToolResult.failure("Bu funksiya əlçatan deyil.")
    outcome = ui.call_on_ui_thread(getattr(ui, method))
    # UI methods answer (ok, message); a bare string means the call itself
    # failed (UI timeout or exception) and is reported as such.
    if isinstance(outcome, tuple) and len(outcome) == 2:
        ok, message = outcome
        return ToolResult(bool(ok), str(message))
    return ToolResult.failure(str(outcome))


@registry.tool(
    name="open_camera",
    description=(
        "Kameranı açır və ƏL İLƏ İDARƏNİ işə salır (görmək üçün look_through_camera "
        "işlət): istifadəçi barmaq hərəkətləri ilə "
        "siçanı idarə edir (açıq ovuc = kursor, baş+şəhadət barmağı sıxmaq = klik, "
        "saxlamaq = sürükləmə, baş+orta barmaq = sağ klik, ✌ = sürüşdürmə, yumruq = pauza). "
        "'Kameranı aç', 'əllə idarə edim', 'barmaqla idarə' kimi istəklər üçün."
    ),
    parameters={"type": "object", "properties": {}},
)
def _open_camera(args: dict, ctx: ToolContext) -> ToolResult:
    return _ui_call(ctx, "open_camera")


@registry.tool(
    name="look_through_camera",
    description=(
        "Kamera ilə BAXIR: istifadəçini, geyimini, üz ifadəsini, əlindəki əşyanı, otağı "
        "görmək üçün. 'Mənə bax', 'nə geyinmişəm', 'əlimdə nə var', 'necə görünürəm' "
        "kimi suallarda çağır. Kamera bağlıdırsa özü qısa müddətə açır. Bu alətdən "
        "sonra sistem kadrları sənə göndərəcək — onlara əsasən cavab ver."
    ),
    parameters={"type": "object", "properties": {}},
    timeout=20.0,
    rate_limit=(4, 30.0),
)
def _look_through_camera(args: dict, ctx: ToolContext) -> ToolResult:
    from services.mira_camera import camera_available, grab_jpeg_frames

    if not camera_available():
        return ToolResult.failure("Kamera üçün opencv-python quraşdırılmayıb.")
    camera = getattr(ctx.ui, "_camera", None)
    frames = grab_jpeg_frames(camera)
    if not frames:
        return ToolResult.failure("Kameradan görüntü ala bilmədim.",
                                  "Kamera başqa proqramda açıq ola bilər.")
    # The frames reach the model right after this response (see MiraLive):
    # images sent while a tool call is pending are not attached to that turn.
    return ToolResult.success("Kadrlar çəkildi, sistem onları indi göndərir. Yalnız 'baxıram' de.",
                              camera_frames=frames)


@registry.tool(
    name="close_camera",
    description="Kameranı və əl ilə idarəni bağlayır.",
    parameters={"type": "object", "properties": {}},
)
def _close_camera(args: dict, ctx: ToolContext) -> ToolResult:
    return _ui_call(ctx, "close_camera")


def tool_summary() -> str:
    """Human-readable inventory, used in the system prompt and for debugging."""
    lines = []
    for level in (Permission.SAFE, Permission.SENSITIVE, Permission.DESTRUCTIVE):
        names = registry.by_permission(level)
        if names:
            lines.append(f"{level.value.upper()}: {', '.join(names)}")
    return "\n".join(lines)
