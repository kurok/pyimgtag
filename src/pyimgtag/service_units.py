"""Generate and install the OS service unit for ``pyimgtag watch``.

Unit generation is pure text (testable on every platform); installation
writes the file into the user's service directory and shells out to
``launchctl`` (macOS) or ``systemctl --user`` (Linux). Windows gets a
printed Task Scheduler recipe — no automation in v1.
"""

from __future__ import annotations

import contextlib
import html
import os
import re
import shlex
import subprocess  # nosec B404 - fixed argv, no shell
import sys
from collections.abc import Callable, Sequence
from pathlib import Path
from platform import system as get_platform_name


def _xml_escape(value: str) -> str:
    """Escape ``& < >`` for plist string bodies (no XML parsing involved)."""
    return html.escape(value, quote=False)


__all__ = [
    "LAUNCHD_LABEL",
    "SYSTEMD_UNIT_NAME",
    "install_service",
    "render_launchd_plist",
    "render_systemd_unit",
    "service_argv",
    "uninstall_service",
    "unit_path",
]

LAUNCHD_LABEL = "com.pyimgtag.watch"
SYSTEMD_UNIT_NAME = "pyimgtag-watch.service"

# Flags that only make sense for the interactive install/uninstall call and
# must not be baked into the unit's ExecStart / ProgramArguments.
_INSTALL_ONLY_FLAGS = frozenset({"--install-service", "--uninstall-service", "--force"})

Runner = Callable[[Sequence[str]], object]


def _default_runner(argv: Sequence[str]) -> object:
    try:
        return subprocess.run(list(argv), check=False, capture_output=True, text=True)  # nosec B603
    except FileNotFoundError:
        # No service manager on PATH (e.g. a container without systemd).
        return subprocess.CompletedProcess(list(argv), 127, "", f"{argv[0]}: command not found")
    except OSError as exc:
        return subprocess.CompletedProcess(list(argv), 126, "", f"{argv[0]}: {exc.strerror}")


# launchctl load/unload exit 0 even when they fail; the failure is a stderr
# line such as "Load failed: 5: Input/output error".
_LAUNCHCTL_FAILED = re.compile(r"^(?:Load|Unload) failed:", re.MULTILINE)

# The job is not loaded (or there is no user service manager to hold it), so
# there is nothing to stop: uninstalling is still a success.
_NOT_LOADED = (
    "not loaded",
    "does not exist",
    "Could not find specified service",
    "No such process",
    "Failed to connect to bus",
)


def _failure(result: object, cmd: Sequence[str]) -> str | None:
    """Return an error line if *result* says *cmd* failed, else ``None``.

    A runner may return ``None`` (test doubles); that counts as success.
    """
    code = getattr(result, "returncode", 0) or 0
    stderr = (getattr(result, "stderr", "") or "").strip()
    if code == 0 and not _LAUNCHCTL_FAILED.search(stderr):
        return None
    detail = stderr or f"exit status {code}"
    return f"Error: {' '.join(shlex.quote(c) for c in cmd)} failed: {detail}"


def _not_loaded(result: object) -> bool:
    stderr = getattr(result, "stderr", "") or ""
    return any(marker in stderr for marker in _NOT_LOADED)


def service_argv(cli_args: Sequence[str], python: str | None = None) -> list[str]:
    """Return the argv the service should run.

    ``cli_args`` are the arguments after the program name (``sys.argv[1:]``);
    install-only flags are stripped and the interpreter + ``-m pyimgtag`` are
    prefixed so the unit does not depend on ``pyimgtag`` being on PATH.
    """
    kept = [a for a in cli_args if a not in _INSTALL_ONLY_FLAGS]
    return [python or sys.executable, "-m", "pyimgtag", *kept]


def unit_path(platform: str | None = None, home: Path | None = None) -> Path | None:
    """Where the unit file lives for *platform*; ``None`` where unsupported (Windows)."""
    plat = platform or get_platform_name()
    base = home or Path.home()
    if plat == "Darwin":
        return base / "Library" / "LaunchAgents" / f"{LAUNCHD_LABEL}.plist"
    if plat == "Linux":
        return base / ".config" / "systemd" / "user" / SYSTEMD_UNIT_NAME
    return None


def render_launchd_plist(argv: Sequence[str], log_path: Path, label: str = LAUNCHD_LABEL) -> str:
    """Return a launchd user-agent plist that keeps ``argv`` running."""
    items = "\n".join(f"        <string>{_xml_escape(a)}</string>" for a in argv)
    return f"""<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
    <key>Label</key>
    <string>{_xml_escape(label)}</string>
    <key>ProgramArguments</key>
    <array>
{items}
    </array>
    <key>RunAtLoad</key>
    <true/>
    <key>KeepAlive</key>
    <true/>
    <key>EnvironmentVariables</key>
    <dict>
        <key>PYIMGTAG_NO_WEB</key>
        <string>1</string>
        <key>PYIMGTAG_NO_UPDATE_CHECK</key>
        <string>1</string>
    </dict>
    <key>StandardOutPath</key>
    <string>{_xml_escape(str(log_path))}</string>
    <key>StandardErrorPath</key>
    <string>{_xml_escape(str(log_path))}</string>
</dict>
</plist>
"""


def _quote_systemd_arg(arg: str) -> str:
    """Quote one argument for systemd ``ExecStart=`` safely.

    Systemd expands ``%`` specifiers even inside quotes, interprets backslashes
    inside single quotes, and splits directives on newlines. Double-quoting
    with ``\\``, ``\"``, and ``%`` escaped avoids all three hazards.
    """
    if "\n" in arg or "\r" in arg:
        raise ValueError("systemd ExecStart arguments must not contain newlines")
    escaped = arg.replace("\\", "\\\\").replace('"', '\\"').replace("%", "%%").replace("$", "$$")
    if not escaped or any(c.isspace() or c in "'\"\\;%$" for c in arg):
        return f'"{escaped}"'
    return escaped


def render_systemd_unit(argv: Sequence[str]) -> str:
    """Return a systemd *user* unit that keeps ``argv`` running."""
    exec_start = " ".join(_quote_systemd_arg(a) for a in argv)
    return f"""[Unit]
Description=pyimgtag watch — continuous incremental photo tagging
After=default.target

[Service]
Type=simple
ExecStart={exec_start}
Restart=on-failure
RestartSec=30
Environment=PYIMGTAG_NO_WEB=1
Environment=PYIMGTAG_NO_UPDATE_CHECK=1

[Install]
WantedBy=default.target
"""


_WINDOWS_TASK = "pyimgtag watch"
#: PowerShell takes each of these as a single quote, also in a path.
_PS_QUOTES = re.compile("(['\u2018\u2019\u201a\u201b])")
_WINDOWS_REMOVAL = (
    f"  Stop-ScheduledTask -TaskName '{_WINDOWS_TASK}'\n"
    f"  Unregister-ScheduledTask -TaskName '{_WINDOWS_TASK}' -Confirm:$false\n"
)


def _powershell_string(value: str) -> str:
    """*value* as a single-quoted PowerShell string: nothing in it is expanded."""
    return "'" + _PS_QUOTES.sub(r"\1\1", value) + "'"


def _windows_recipe(argv: Sequence[str]) -> str:
    # A task that starts at logon must not open a dashboard, as on the other systems.
    if not {"--web", "--no-web"} & set(argv):
        argv = [*argv, "--no-web"]
    # The cmdlets, not schtasks: Windows PowerShell and PowerShell 7 pass quotes to
    # a program differently, and schtasks takes no command over 261 characters.
    program = _powershell_string(subprocess.list2cmdline(list(argv[:1])))
    arguments = _powershell_string(subprocess.list2cmdline(list(argv[1:])))
    # A task is ended after three days, and is not run on battery, unless told.
    line = (
        f"Register-ScheduledTask -TaskName '{_WINDOWS_TASK}' -RunLevel Limited "
        "-Trigger (New-ScheduledTaskTrigger -AtLogOn) "
        f"-Action (New-ScheduledTaskAction -Execute {program} -Argument {arguments}) "
        "-Settings (New-ScheduledTaskSettingsSet -ExecutionTimeLimit ([TimeSpan]::Zero) "
        "-AllowStartIfOnBatteries -DontStopIfGoingOnBatteries)"
    )
    text = (
        "Windows: service automation is not implemented. Create a scheduled task that\n"
        "starts at logon and keeps running, from an elevated PowerShell:\n\n"
        f"  {line}\n\n"
        "Remove it with:\n\n"
        f"{_WINDOWS_REMOVAL}"
    )
    if any("%" in arg for arg in argv):
        text += (
            "\nThe command has a percent sign. PowerShell takes it as text, but Task Scheduler\n"
            "replaces %name% of an environment variable when the task starts.\n"
        )
    return text


def install_service(
    cli_args: Sequence[str],
    *,
    force: bool = False,
    platform: str | None = None,
    home: Path | None = None,
    runner: Runner | None = None,
    python: str | None = None,
) -> int:
    """Write and load the service unit. Returns a process exit code."""
    plat = platform or get_platform_name()
    argv = service_argv(cli_args, python=python)
    path = unit_path(plat, home)
    if path is None:
        print(_windows_recipe(argv), file=sys.stderr)
        return 0
    if path.exists() and not force:
        print(
            f"Error: {path} already exists — re-run with --force to overwrite it "
            "(or --uninstall-service first).",
            file=sys.stderr,
        )
        return 1
    run = runner or _default_runner
    path.parent.mkdir(parents=True, exist_ok=True)
    if plat == "Darwin":
        log_path = (home or Path.home()) / "Library" / "Logs" / "pyimgtag-watch.log"
        log_path.parent.mkdir(parents=True, exist_ok=True)
        if path.exists():
            run(["launchctl", "unload", str(path)])
        path.write_text(render_launchd_plist(argv, log_path), encoding="utf-8")
        with contextlib.suppress(OSError):
            path.chmod(0o600)
        cmd = ["launchctl", "load", "-w", str(path)]
    else:
        existed = path.exists()
        path.write_text(render_systemd_unit(argv), encoding="utf-8")
        with contextlib.suppress(OSError):
            path.chmod(0o600)
        run(["systemctl", "--user", "daemon-reload"])
        cmd = ["systemctl", "--user", "enable", "--now", SYSTEMD_UNIT_NAME]
        if existed and force:
            run(cmd)
            cmd = ["systemctl", "--user", "restart", SYSTEMD_UNIT_NAME]
    error = _failure(run(cmd), cmd)
    print(f"Wrote {path}", file=sys.stderr)
    if error:
        print(error, file=sys.stderr)
        print(
            "The unit file was written but the service is not running. Fix the "
            "error above and re-run with --force, or remove the unit with "
            "--uninstall-service.",
            file=sys.stderr,
        )
        return 1
    print(f"Ran: {' '.join(shlex.quote(c) for c in cmd)}", file=sys.stderr)
    print(f"Service command: {' '.join(shlex.quote(a) for a in argv)}", file=sys.stderr)
    return 0


def uninstall_service(
    *,
    platform: str | None = None,
    home: Path | None = None,
    runner: Runner | None = None,
) -> int:
    """Unload and remove the unit written by :func:`install_service`."""
    plat = platform or get_platform_name()
    path = unit_path(plat, home)
    if path is None:
        print(
            f"Windows: run in an elevated PowerShell:\n\n{_WINDOWS_REMOVAL}",
            end="",
            file=sys.stderr,
        )
        return 0
    if not path.exists():
        print(f"Nothing to do: {path} does not exist.", file=sys.stderr)
        return 0
    run = runner or _default_runner
    if plat == "Darwin":
        cmd = ["launchctl", "unload", "-w", str(path)]
    else:
        cmd = ["systemctl", "--user", "disable", "--now", SYSTEMD_UNIT_NAME]
    result = run(cmd)
    error = _failure(result, cmd)
    if error and not _not_loaded(result):
        # The job may still be loaded: keep the unit so a retry can stop it.
        print(error, file=sys.stderr)
        print(f"Kept {path} so --uninstall-service can be retried.", file=sys.stderr)
        return 1
    try:
        os.remove(path)
    except OSError as exc:
        print(f"Error: could not remove {path}: {exc}", file=sys.stderr)
        return 1
    if plat != "Darwin":
        run(["systemctl", "--user", "daemon-reload"])
    print(f"Removed {path}", file=sys.stderr)
    if error:
        print("(the service was not loaded)", file=sys.stderr)
        return 0
    print(f"Ran: {' '.join(shlex.quote(c) for c in cmd)}", file=sys.stderr)
    return 0
