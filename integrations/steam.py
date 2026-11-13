"""Steam library control: find, launch, install and uninstall games.

Game discovery reads Steam's own local files (libraryfolders.vdf and the
appmanifest_*.acf files) rather than calling the Web API. That needs no API
key, works offline, is instant, and — most importantly — reflects what is
actually installed on *this* machine, which is what the user is asking about.

Actions go through the steam:// protocol, which is Steam's supported entry
point. Nothing here touches Steam's files or processes directly; uninstalling
by deleting folders would corrupt the library.
"""

from __future__ import annotations

import re
import time
import winreg
from dataclasses import dataclass
from pathlib import Path

import computer as C
from agent.language import ascii_fold
from agent.registry import ToolContext, ToolResult

_APPID_RE = re.compile(r'"appid"\s*"(\d+)"', re.IGNORECASE)
_NAME_RE = re.compile(r'"name"\s*"([^"]+)"', re.IGNORECASE)
_STATE_RE = re.compile(r'"StateFlags"\s*"(\d+)"', re.IGNORECASE)
_LIBPATH_RE = re.compile(r'"path"\s*"([^"]+)"', re.IGNORECASE)

# Not games — Steam ships these as library entries.
_EXCLUDED_APPIDS = {"228980"}  # Steamworks Common Redistributables


@dataclass(frozen=True)
class Game:
    appid: str
    name: str
    installed: bool
    library: str = ""


def steam_path() -> Path | None:
    """Steam's install directory, from the registry."""
    for hive, key, value in (
        (winreg.HKEY_CURRENT_USER, r"Software\Valve\Steam", "SteamPath"),
        (winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\WOW6432Node\Valve\Steam", "InstallPath"),
        (winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\Valve\Steam", "InstallPath"),
    ):
        try:
            with winreg.OpenKey(hive, key) as handle:
                path = Path(winreg.QueryValueEx(handle, value)[0])
                if path.is_dir():
                    return path
        except OSError:
            continue
    return None


def library_folders() -> list[Path]:
    """Every Steam library on this machine, main one first."""
    root = steam_path()
    if root is None:
        return []
    libraries = [root]
    vdf = root / "steamapps" / "libraryfolders.vdf"
    try:
        content = vdf.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return libraries
    for match in _LIBPATH_RE.finditer(content):
        candidate = Path(match.group(1).replace("\\\\", "\\"))
        if candidate.is_dir() and candidate not in libraries:
            libraries.append(candidate)
    return libraries


def installed_games() -> list[Game]:
    """Games with an app manifest, i.e. installed or mid-install."""
    games: dict[str, Game] = {}
    for library in library_folders():
        steamapps = library / "steamapps"
        if not steamapps.is_dir():
            continue
        try:
            manifests = list(steamapps.glob("appmanifest_*.acf"))
        except OSError:
            continue
        for manifest in manifests:
            try:
                content = manifest.read_text(encoding="utf-8", errors="replace")
            except OSError:
                continue
            appid_match = _APPID_RE.search(content)
            name_match = _NAME_RE.search(content)
            if not appid_match or not name_match:
                continue
            appid = appid_match.group(1)
            if appid in _EXCLUDED_APPIDS or appid in games:
                continue
            state = int(_STATE_RE.search(content).group(1)) if _STATE_RE.search(content) else 0
            games[appid] = Game(
                appid=appid,
                name=name_match.group(1).strip(),
                installed=bool(state & 4),  # StateFlagFullyInstalled
                library=str(library),
            )
    return sorted(games.values(), key=lambda g: g.name.casefold())


def acronym(name: str) -> str:
    """Initials plus any trailing number: "Counter-Strike 2" -> "cs2".

    Generated rather than hardcoded, so ETS2, GTA and future titles all work
    without a maintained alias table.
    """
    words = [w for w in re.split(r"[^a-z0-9]+", ascii_fold(name)) if w]
    if not words:
        return ""
    letters = "".join(w[0] for w in words if not w.isdigit())
    trailing = words[-1] if words[-1].isdigit() else ""
    result = letters + trailing
    # A one-character acronym ("Soundpad" -> "s") matches far too much.
    return result if len(result) >= 2 else ""


def _score(needle: str, name: str) -> int:
    """Higher is better; 0 means no match."""
    n, h = ascii_fold(needle), ascii_fold(name)
    if not n or not h:
        return 0
    if n == h:
        return 100
    if acronym(name) and n == acronym(name):
        return 90
    if h.startswith(n):
        return 80
    if n in h:
        return 60
    needle_words = [w for w in re.split(r"[^a-z0-9]+", n) if w]
    name_words = [w for w in re.split(r"[^a-z0-9]+", h) if w]
    if needle_words and all(any(nw == w or w.startswith(nw) for w in name_words)
                            for nw in needle_words):
        return 50
    return 0


def find_game(query: str) -> tuple[Game | None, list[Game]]:
    """Best matching installed game, plus any other close matches.

    The query is also tried with Azerbaijani case suffixes removed, so
    "CS2-ni sil" and "Counter-Strike 2-ni" resolve the same as the bare name.
    """
    from agent.language import possible_stems

    query = " ".join((query or "").split())
    if not query:
        return None, []

    candidates = {query} | possible_stems(query)
    games = installed_games()
    scored: list[tuple[int, Game]] = []
    for game in games:
        best = max((_score(c, game.name) for c in candidates), default=0)
        if best > 0:
            scored.append((best, game))

    if not scored:
        return None, []
    scored.sort(key=lambda item: (-item[0], item[1].name.casefold()))
    return scored[0][1], [g for _, g in scored[1:4]]


def _protocol(command: str) -> bool:
    """Fire a steam:// URL."""
    import os

    try:
        os.startfile(f"steam://{command}")
        return True
    except OSError as exc:
        print(f"[steam] protocol failed: {exc}")
        return False


def _ensure_steam(ctx: ToolContext) -> ToolResult | None:
    result = C.open_application("steam", focus=False)
    if not result.ok:
        return ToolResult.failure("Steam açıla bilmədi.", result.detail)
    return None


# ── Tools ────────────────────────────────────────────────────────────────────

def list_games(ctx: ToolContext, limit: int = 30) -> ToolResult:
    if steam_path() is None:
        return ToolResult.failure("Steam bu kompüterdə tapılmadı.")
    games = installed_games()
    if not games:
        return ToolResult.failure("Steam kitabxanasında quraşdırılmış oyun tapılmadı.")
    shown = games[:max(1, limit)]
    body = "\n".join(
        f"• {g.name}{'' if g.installed else '  (yüklənir/natamam)'}" for g in shown
    )
    extra = f"\n… və daha {len(games) - len(shown)} oyun." if len(games) > len(shown) else ""
    return ToolResult.success(f"Steam kitabxanasındakı oyunlar:\n{body}{extra}",
                              f"{len(games)} oyun")


def launch_game(query: str, ctx: ToolContext) -> ToolResult:
    """Start a game and verify a new process actually appeared."""
    if steam_path() is None:
        return ToolResult.failure("Steam bu kompüterdə tapılmadı.")

    step_find = "Oyun tapılır"
    ctx.step(step_find)
    game, others = find_game(query)
    if game is None:
        library = ", ".join(g.name for g in installed_games()[:8]) or "boş"
        ctx.done(step_find, ok=False)
        return ToolResult.failure(
            f"'{query}' kitabxanada tapılmadı.", f"Mövcud oyunlar: {library}"
        )
    if not game.installed:
        ctx.done(step_find, ok=False)
        return ToolResult.failure(
            f"{game.name} tam quraşdırılmayıb.", "Əvvəlcə yüklənməsi lazımdır."
        )
    ctx.done(step_find, detail=game.name)
    ctx.check_cancelled()

    failure = _ensure_steam(ctx)
    if failure is not None:
        return failure

    step_launch = f"{game.name} başladılır"
    ctx.step(step_launch)
    before = {p.pid for p in __import__("psutil").process_iter()}
    if not _protocol(f"rungameid/{game.appid}"):
        ctx.done(step_launch, ok=False)
        return ToolResult.failure(f"{game.name} başladıla bilmədi.")

    # Games are slow; poll for a genuinely new process rather than assuming.
    import psutil

    deadline = time.monotonic() + 75
    launched = False
    while time.monotonic() < deadline:
        if ctx.task is not None and ctx.task.cancelled:
            return ToolResult.failure("Oyun başladılması ləğv edildi.")
        now = {p.pid for p in psutil.process_iter()}
        if len(now - before) >= 3:  # a game brings up several processes
            launched = True
            break
        if not ctx.sleep(1.5):
            return ToolResult.failure("Oyun başladılması ləğv edildi.")

    ctx.done(step_launch, ok=launched)
    if not launched:
        return ToolResult.failure(
            f"{game.name} üçün başlatma əmrini verdim, amma açıldığını təsdiqləyə bilmədim.",
            "Steam yeniləmə edirsə uzun çəkə bilər.",
        )
    return ToolResult.success(f"{game.name} başladıldı və işlədiyini təsdiqlədim.",
                              f"appid {game.appid}")


def install_game(query: str, ctx: ToolContext) -> ToolResult:
    """Open Steam's install flow. Steam itself asks for the final confirmation."""
    if steam_path() is None:
        return ToolResult.failure("Steam bu kompüterdə tapılmadı.")

    game, _ = find_game(query)
    if game is not None and game.installed:
        return ToolResult.success(f"{game.name} artıq quraşdırılıb.")

    failure = _ensure_steam(ctx)
    if failure is not None:
        return failure

    step = "Yükləmə səhifəsi açılır"
    ctx.step(step)
    if game is not None:
        opened = _protocol(f"install/{game.appid}")
        label = game.name
    else:
        # Not in the library — open the store search so the user can pick it.
        from urllib.parse import quote

        opened = _protocol(f"store/search/?term={quote(query)}") or _protocol("open/games")
        label = query
    ctx.done(step, ok=opened)
    if not opened:
        return ToolResult.failure(f"{label} üçün yükləmə açıla bilmədi.")

    if game is None:
        return ToolResult.success(
            f"'{query}' kitabxanada yoxdur — Steam mağazasında axtarışı açdım.",
            "Yükləməni Steam üzərindən təsdiqləməlisiniz.",
        )
    return ToolResult.success(
        f"{game.name} üçün Steam yükləmə pəncərəsini açdım.",
        "Yükləməni Steam-də təsdiqləyin.",
    )


def uninstall_game(query: str, ctx: ToolContext) -> ToolResult:
    """Start Steam's uninstall flow for a game, then verify it is gone."""
    if steam_path() is None:
        return ToolResult.failure("Steam bu kompüterdə tapılmadı.")

    game, _ = find_game(query)
    if game is None:
        return ToolResult.failure(f"'{query}' kitabxanada tapılmadı.")

    failure = _ensure_steam(ctx)
    if failure is not None:
        return failure

    step = f"{game.name} silinir"
    ctx.step(step)
    if not _protocol(f"uninstall/{game.appid}"):
        ctx.done(step, ok=False)
        return ToolResult.failure(f"{game.name} silinmə əmri göndərilə bilmədi.")

    # Steam shows its own confirmation dialog, so the manifest may legitimately
    # take a while to disappear — and may never, if the user declines there.
    removed = False
    deadline = time.monotonic() + 45
    while time.monotonic() < deadline:
        if not any(g.appid == game.appid for g in installed_games()):
            removed = True
            break
        if not ctx.sleep(2.0):
            break

    ctx.done(step, ok=removed)
    if removed:
        return ToolResult.success(f"{game.name} silindi və silindiyini təsdiqlədim.")
    return ToolResult.failure(
        f"{game.name} üçün silmə pəncərəsini açdım, amma silindiyini təsdiqləyə bilmədim.",
        "Steam-də təsdiq gözlənilir ola bilər.",
    )
