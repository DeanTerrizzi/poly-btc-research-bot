import json
import plistlib
import subprocess
from pathlib import Path

from polybtc.service import HISTORY, RECORD, agents, job_state, project_dir, status

PROJECT = Path("/Users/someone/Projects/Poly-BTC-Bot")


def test_recorder_runs_at_login_and_restarts():
    job = agents(PROJECT, "/venv/bin/python")[RECORD]
    assert job["ProgramArguments"][:3] == ["/venv/bin/python", "-m", "polybtc.recorder"]
    assert job["RunAtLoad"] and job["KeepAlive"]
    assert job["WorkingDirectory"] == str(PROJECT)
    assert job["StandardOutPath"] == str(PROJECT / "data" / "logs" / "record.log")
    assert job["EnvironmentVariables"]["PYTHONUNBUFFERED"] == "1"


def test_history_runs_every_hour():
    job = agents(PROJECT, "/venv/bin/python")[HISTORY]
    assert job["ProgramArguments"][1:] == ["-m", "polybtc.history"]
    assert job["StartCalendarInterval"] == {"Minute": 20}
    assert "KeepAlive" not in job


def test_job_definitions_are_valid_plists():
    for job in agents(PROJECT, "/venv/bin/python").values():
        assert plistlib.loads(plistlib.dumps(job)) == job


def test_project_dir_is_this_repository():
    assert (project_dir() / "pyproject.toml").exists()


def fake_launchctl(states: dict[str, str]):
    def run(cmd, capture_output=True, text=False):
        label = cmd[-1].rsplit("/", 1)[-1]
        if label not in states:
            return subprocess.CompletedProcess(cmd, 113, "", "Could not find service")
        return subprocess.CompletedProcess(cmd, 0, states[label], "")
    return run


def test_job_state_reads_launchctl():
    running = "\tstate = running\n\tpid = 4242\n\truns = 3\n"
    waiting = "\tstate = not running\n\tlast exit code = 0\n"
    run = fake_launchctl({RECORD: running, HISTORY: waiting})
    assert job_state(RECORD, run) == (True, "running (process 4242)")
    assert job_state(HISTORY, run) == (True, "waiting (last run exited: 0)")
    assert job_state("com.polybtc.nothing", run) == (False, "not installed")


def test_status_summarises_what_was_saved(tmp_path, capsys):
    now = 1_794_978_000.0  # 2026-11-18 05:00 UTC
    day = tmp_path / "data" / "2026-11-18"
    day.mkdir(parents=True)
    (day / "index.jsonl").write_text(json.dumps({"t": 1_794_977_990, "px": 64000.5}) + "\n")
    (day / "quotes.jsonl").write_text("{}\n" * 12)
    spot = {"t": now - 1, "est": 64001.25,
            "q": {"coinbase": [64001.0, 64001.01, 0.2], "kraken": [64000.0, 64000.1, 45.0]}}
    (day / "spot.jsonl").write_text(json.dumps(spot) + "\n")
    status(tmp_path, run=fake_launchctl({}), now=now)
    out = capsys.readouterr().out
    assert "Live price: 64,001.25 from 1 of 2 exchanges (coinbase)" in out
    assert "not installed" in out and "polybtc-service install" in out
    assert "last second saved 10 seconds ago, at 64,000.50" in out
    assert "12 quote changes" in out
