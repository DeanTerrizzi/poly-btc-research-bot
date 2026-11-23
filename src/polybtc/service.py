"""polybtc-service: runs the bot's jobs by themselves on this Mac.

  uv run polybtc-service install     set it up, or restart it after changing the code
  uv run polybtc-service status      is it running, and what has it saved today?
  uv run polybtc-service log         the recorder's latest lines
  uv run polybtc-service uninstall   stop it and remove it

Two macOS background jobs (launchd agents in ~/Library/LaunchAgents):
- com.polybtc.record runs the recorder whenever you're logged in, and restarts it if it
  crashes. While the Mac sleeps it pauses. When it wakes it carries on and fetches the index
  seconds it missed, up to a day.
- com.polybtc.history downloads history every hour at 20 past, and once at login. A run
  missed while the Mac slept happens when it wakes. It fetches only days it doesn't have yet.

Logs go to data/logs/record.log and data/logs/history.log.
"""

from __future__ import annotations

import argparse
import os
import plistlib
import subprocess
import sys
import time
from datetime import UTC, datetime
from pathlib import Path

from polybtc.history import days_with
from polybtc.recorder import Files

AGENTS = Path.home() / "Library" / "LaunchAgents"
RECORD, HISTORY = "com.polybtc.record", "com.polybtc.history"
LABELS = (RECORD, HISTORY)


def project_dir() -> Path:
    return Path(__file__).resolve().parents[2]


def agents(project: Path, python: str) -> dict[str, dict]:
    """The launchd job definitions, by label."""
    logs = project / "data" / "logs"
    common = {
        "WorkingDirectory": str(project),
        "EnvironmentVariables": {"PYTHONUNBUFFERED": "1"},  # log lines appear as they happen
    }
    return {
        RECORD: {
            "Label": RECORD,
            "ProgramArguments": [python, "-m", "polybtc.recorder", "--status-every", "60"],
            "RunAtLoad": True,  # at login, including right after the Mac starts up
            "KeepAlive": True,  # and again if it ever stops
            "ThrottleInterval": 30,  # but no more than every 30 seconds
            "ProcessType": "Interactive",  # don't let macOS slow its once-a-second timer
            "StandardOutPath": str(logs / "record.log"),
            "StandardErrorPath": str(logs / "record.log"),
            **common,
        },
        HISTORY: {
            "Label": HISTORY,
            "ProgramArguments": [python, "-m", "polybtc.history"],
            "RunAtLoad": True,
            "StartCalendarInterval": {"Minute": 20},  # every hour; on wake if it slept through
            "ProcessType": "Background",
            "StandardOutPath": str(logs / "history.log"),
            "StandardErrorPath": str(logs / "history.log"),
            **common,
        },
    }


def domain() -> str:
    return f"gui/{os.getuid()}"


def _unload(label: str, run=subprocess.run) -> None:
    """Stop and unload a job if it's loaded, waiting until it's really gone."""
    run(["launchctl", "bootout", f"{domain()}/{label}"], capture_output=True)
    for _ in range(20):
        if run(["launchctl", "print", f"{domain()}/{label}"], capture_output=True).returncode:
            return
        time.sleep(0.5)


def install(project: Path, python: str = sys.executable) -> None:
    if not (project / "pyproject.toml").exists():
        sys.exit("Run this from the project folder: uv run polybtc-service install")
    (project / "data" / "logs").mkdir(parents=True, exist_ok=True)
    AGENTS.mkdir(parents=True, exist_ok=True)
    for label, definition in agents(project, python).items():
        path = AGENTS / f"{label}.plist"
        with path.open("wb") as f:
            plistlib.dump(definition, f)
        _unload(label)
        subprocess.run(["launchctl", "bootstrap", domain(), str(path)], check=True)
    print("Installed. Whenever this Mac is on and you're logged in, the recorder runs by itself")
    print("and restarts if it stops, and history downloads every hour.")
    print("Check on it with:  uv run polybtc-service status")


def uninstall() -> None:
    for label in LABELS:
        _unload(label)
        (AGENTS / f"{label}.plist").unlink(missing_ok=True)
    print("Removed. Nothing will start by itself any more.")


def job_state(label: str, run=subprocess.run) -> tuple[bool, str]:
    """(installed, a few words on its state) from launchctl."""
    result = run(["launchctl", "print", f"{domain()}/{label}"], capture_output=True, text=True)
    if result.returncode:
        return False, "not installed"
    fields = {}
    for line in result.stdout.splitlines():
        key, sep, value = line.strip().partition(" = ")
        if sep and key in ("state", "pid", "last exit code", "runs"):
            fields.setdefault(key, value)
    if fields.get("state") == "running":
        return True, f"running (process {fields.get('pid', '?')})"
    code = fields.get("last exit code", "")
    return True, "waiting" + (f" (last run exited: {code})" if code else "")


def _ago(seconds: float) -> str:
    if seconds < 120:
        return f"{seconds:.0f} seconds ago"
    if seconds < 7200:
        return f"{seconds / 60:.0f} minutes ago"
    return f"{seconds / 3600:.1f} hours ago"


def _count_lines(path: Path) -> int:
    if not path.exists():
        return 0
    with path.open("rb") as f:
        return sum(1 for _ in f)


def status(project: Path, run=subprocess.run, now: float | None = None) -> None:
    now = time.time() if now is None else now
    data = project / "data"
    for label, what in ((RECORD, "Recorder"), (HISTORY, "History")):
        installed, state = job_state(label, run)
        hint = "" if installed else "  (set it up: uv run polybtc-service install)"
        print(f"{what + ':':<10} {state}{hint}")

    files = Files(data)
    last = files.last_row("index", now)
    if last:
        print(f"BTC index:  last second saved {_ago(now - last['t'])}, at {last['px']:,.2f}")
    else:
        print("BTC index:  nothing saved in the last two days")
    spot = files.last_row("spot", now)
    if spot:
        names = sorted(spot.get("q") or {})
        fresh = [n for n in names if spot["q"][n][2] <= 10]
        est = f"{spot['est']:,.2f}" if spot.get("est") is not None else "none"
        print(f"Live price: {est} from {len(fresh)} of {len(names)} exchanges "
              f"({', '.join(fresh) or 'none fresh'}), read {_ago(now - spot['t'])}")
    today = data / datetime.fromtimestamp(now, UTC).strftime("%Y-%m-%d")
    print(f"Today (UTC): {_count_lines(today / 'quotes.jsonl'):,} quote changes, "
          f"{_count_lines(today / 'windows.jsonl'):,} windows settled")
    error = files.last_row("events", now)
    if error and error.get("event") == "error":
        print(f"Last error: {_ago(now - error['t'])}, {error.get('part')}: "
              f"{error.get('error', '')[:120]}")
    history = days_with(data, "windows")
    if history:
        print(f"History:    {len(history)} days of windows, {history[0]} to {history[-1]}")
    log = data / "logs" / "record.log"
    if log.exists():
        lines = log.read_text(errors="replace").splitlines()[-4:]
        print("\nLatest from data/logs/record.log:")
        print("\n".join("  " + line for line in lines))


def show_log(project: Path, lines: int = 30) -> None:
    log = project / "data" / "logs" / "record.log"
    if not log.exists():
        print("No log yet. Is the service installed? uv run polybtc-service status")
        return
    print("\n".join(log.read_text(errors="replace").splitlines()[-lines:]))
    print(f"\nTo watch it live:  tail -f {log.relative_to(project)}   (Ctrl+C stops watching)")


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(
        description=__doc__.split("\n")[0], formatter_class=argparse.RawDescriptionHelpFormatter
    )
    parser.add_argument("command", choices=["install", "uninstall", "status", "log"])
    args = parser.parse_args(argv)
    if sys.platform != "darwin":
        sys.exit("The background service is for macOS.")
    project = project_dir()
    if args.command == "install":
        install(project)
    elif args.command == "uninstall":
        uninstall()
    elif args.command == "status":
        status(project)
    else:
        show_log(project)


if __name__ == "__main__":
    main()
