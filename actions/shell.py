"""Controlled system-command execution.

The model may only run commands from an explicit allowlist, and only with
validated arguments. A blocklist was previously used here; it is not a usable
control, because the space of destructive Windows commands is unbounded while
an allowlist is finite and reviewable.

Two properties do the real work:
  * shell=False everywhere — the command is an argv list, so shell
    metacharacters (&, |, >, `, $()) are inert literals, not syntax.
  * every argument is validated against the spec for that command, so an
    allowed command cannot be steered into an unintended operation.

Anything not on the list is refused with a message that tells the model which
purpose-built tool to use instead. Most of what this used to be asked for
(battery, CPU, network, disk) is already covered by actions/sys_info.py.
"""

from __future__ import annotations

import re
import shutil
import subprocess
from dataclasses import dataclass, field

MAX_OUTPUT_CHARS = 2000
DEFAULT_TIMEOUT = 20

_HOST_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:-]{0,252}$")
_PROCESS_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9 ._-]{0,63}$")


@dataclass(frozen=True)
class CommandSpec:
    executable: str
    description: str
    allowed_flags: frozenset[str] = field(default_factory=frozenset)
    # Flags that consume the following token as a bounded integer value
    # (e.g. ping -n 4). Without this the value would be mistaken for an operand.
    value_flags: frozenset[str] = field(default_factory=frozenset)
    value_max: int = 60
    # None = no positional operand permitted; otherwise the validator name.
    operand: str | None = None
    operand_required: bool = False
    max_operands: int = 1
    timeout: int = DEFAULT_TIMEOUT


# Read-only diagnostics only. Nothing here writes to disk, changes system
# state, installs software, or reaches the network beyond a name/ICMP probe.
ALLOWED_COMMANDS: dict[str, CommandSpec] = {
    "ipconfig": CommandSpec(
        "ipconfig", "Network interface configuration",
        allowed_flags=frozenset({"/all", "/displaydns"}),
    ),
    "ping": CommandSpec(
        "ping", "Reachability test for a host",
        allowed_flags=frozenset({"-n", "-w", "-4", "-6"}),
        value_flags=frozenset({"-n", "-w"}), value_max=10000,
        operand="host", operand_required=True, timeout=25,
    ),
    "nslookup": CommandSpec(
        "nslookup", "DNS lookup",
        operand="host", operand_required=True,
    ),
    "tasklist": CommandSpec(
        "tasklist", "List running processes",
        allowed_flags=frozenset({"/svc", "/v"}),
    ),
    "systeminfo": CommandSpec("systeminfo", "Operating system summary", timeout=45),
    "whoami": CommandSpec(
        "whoami", "Current user",
        allowed_flags=frozenset({"/user", "/groups"}),
    ),
    "hostname": CommandSpec("hostname", "Machine name"),
    "getmac": CommandSpec("getmac", "Network adapter MAC addresses"),
    "netstat": CommandSpec(
        "netstat", "Active network connections",
        allowed_flags=frozenset({"-a", "-n", "-o", "-b"}), timeout=30,
    ),
    "where": CommandSpec(
        "where", "Locate an executable on PATH",
        operand="process", operand_required=True,
    ),
    "ver": CommandSpec("ver", "Windows version"),
}

# Commands the model is likely to reach for, mapped to the right tool instead.
_REDIRECTS = {
    "shutdown": "Sistemi kapatma bu asistanda desteklenmiyor.",
    "restart": "Sistemi yeniden baslatma bu asistanda desteklenmiyor.",
    "del": "Dosya silme desteklenmiyor.",
    "rm": "Dosya silme desteklenmiyor.",
    "rmdir": "Klasor silme desteklenmiyor.",
    "format": "Disk bicimlendirme desteklenmiyor.",
    "reg": "Kayit defteri duzenleme desteklenmiyor.",
    "diskpart": "Disk yonetimi desteklenmiyor.",
    "bcdedit": "Onyukleme yapilandirmasi desteklenmiyor.",
    "taskkill": "Uygulama kapatmak icin close_app aracini kullan.",
    "start": "Uygulama acmak icin open_app aracini kullan.",
    "curl": "Web icerigi icin browser_control aracini kullan.",
    "powershell": "Serbest PowerShell calistirilamaz.",
    "pwsh": "Serbest PowerShell calistirilamaz.",
    "cmd": "Serbest komut istemi calistirilamaz.",
    "wmic": "Sistem bilgisi icin sys_info aracini kullan.",
    "systempropertiesadvanced": "Sistem ayarlari degistirilemez.",
}


def _split_command(command: str) -> list[str]:
    """Tokenise without shell semantics.

    Quoted segments are kept together; everything else splits on whitespace.
    Note this is only for parsing — the result is passed to subprocess as argv
    with shell=False, so no token is ever re-interpreted as syntax.
    """
    tokens: list[str] = []
    current: list[str] = []
    quote: str | None = None
    for char in command.strip():
        if quote:
            if char == quote:
                quote = None
            else:
                current.append(char)
        elif char in ('"', "'"):
            quote = char
        elif char.isspace():
            if current:
                tokens.append("".join(current))
                current = []
        else:
            current.append(char)
    if current:
        tokens.append("".join(current))
    return tokens


def _validate_operand(kind: str, value: str) -> tuple[bool, str]:
    if kind == "host":
        if not _HOST_RE.match(value):
            return False, f"Gecersiz adres: {value}"
        return True, ""
    if kind == "process":
        if not _PROCESS_RE.match(value):
            return False, f"Gecersiz program adi: {value}"
        return True, ""
    return False, f"Bilinmeyen parametre turu: {kind}"


def describe_allowed_commands() -> str:
    lines = [f"{name} — {spec.description}" for name, spec in sorted(ALLOWED_COMMANDS.items())]
    return "Izin verilen komutlar:\n" + "\n".join(lines)


def validate_command(command: str) -> tuple[bool, str, list[str], CommandSpec | None]:
    """Check a command against the allowlist.

    Returns (ok, error_message, argv, spec).
    """
    tokens = _split_command(command or "")
    if not tokens:
        return False, "Komut belirtilmedi.", [], None

    name = tokens[0].lower().removesuffix(".exe")
    spec = ALLOWED_COMMANDS.get(name)
    if spec is None:
        hint = _REDIRECTS.get(name)
        if hint:
            return False, f"Guvenlik: {hint}", [], None
        return False, (
            f"Guvenlik: '{name}' izin verilen komut degil. "
            f"{describe_allowed_commands()}"
        ), [], None

    argv = [spec.executable]
    operands = 0
    expect_value_for: str | None = None
    for token in tokens[1:]:
        if expect_value_for is not None:
            flag = expect_value_for
            expect_value_for = None
            if not token.isdigit() or not (0 < int(token) <= spec.value_max):
                return False, (
                    f"Guvenlik: '{flag}' icin gecersiz deger: {token} "
                    f"(1-{spec.value_max} arasi sayi bekleniyor)."
                ), [], None
            argv.append(token)
            continue

        if token.startswith("-") or token.startswith("/"):
            if token.lower() not in spec.allowed_flags:
                return False, (
                    f"Guvenlik: '{name}' icin '{token}' parametresine izin yok. "
                    f"Izin verilenler: {', '.join(sorted(spec.allowed_flags)) or 'yok'}"
                ), [], None
            argv.append(token)
            if token.lower() in spec.value_flags:
                expect_value_for = token
            continue

        if spec.operand is None:
            return False, f"Guvenlik: '{name}' ek parametre kabul etmiyor.", [], None
        operands += 1
        if operands > spec.max_operands:
            return False, f"Guvenlik: '{name}' icin cok fazla parametre.", [], None
        ok, err = _validate_operand(spec.operand, token)
        if not ok:
            return False, f"Guvenlik: {err}", [], None
        argv.append(token)

    if expect_value_for is not None:
        return False, f"Guvenlik: '{expect_value_for}' bir deger bekliyor.", [], None
    if spec.operand_required and operands == 0:
        return False, f"'{name}' bir hedef gerektiriyor.", [], None

    return True, "", argv, spec


def shell_run(command: str, timeout: int | None = None) -> str:
    """Run an allowlisted diagnostic command and return its output."""
    ok, error, argv, spec = validate_command(command)
    if not ok:
        return error

    assert spec is not None
    if shutil.which(argv[0]) is None:
        return f"'{argv[0]}' bu sistemde bulunamadi."

    effective_timeout = min(int(timeout or spec.timeout), 60)
    try:
        result = subprocess.run(
            argv,
            shell=False,
            capture_output=True,
            text=True,
            timeout=effective_timeout,
            encoding="utf-8",
            errors="replace",
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
    except subprocess.TimeoutExpired:
        return f"Komut zaman asimina ugradi ({effective_timeout}s)."
    except OSError as exc:
        return f"Komut calistirilamadi: {exc}"

    output = (result.stdout or "").strip()
    if not output:
        output = (result.stderr or "").strip()
    if not output:
        return "Komut calisti (cikti yok)."
    if len(output) > MAX_OUTPUT_CHARS:
        output = output[:MAX_OUTPUT_CHARS] + "\n... (cikti kisaltildi)"
    return output
