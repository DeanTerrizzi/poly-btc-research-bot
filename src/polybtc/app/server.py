"""The app's local server. It listens on 127.0.0.1 only, so only this Mac can reach it.

    GET  /                        the app (static/index.html)
    GET  /api/live                the recorder's snapshot of this second (data/live.json)
    GET  /api/series?slug=..      a window's charts: price, feed, fair values and quotes;
                                  or ?h=5m|15m for the open window of that length
    GET  /api/windows?days=2&h=5m settled windows the recorder saw (of one length), newest first
    GET  /api/paper?account=..&h= a paper account ("model", "kalshi", "maker", "late",
                                  "makerlate", "snap", "rewards" or "ai") for one window length
                                  (5m or 15m): summary, trades, equity
    GET  /api/research?h=15m      one window length's latest reports, and whether one is running
    POST /api/research/run        make one window length's report again: {"kind": "history" |
                                  "recorded" | "strategies" | "making" | "tape" | "indicators" |
                                  "scalp" | "timing" | "btc" | "edges" | "ai", "h": "5m" |
                                  "15m"}: "ai" also retrains that length's model, which the
                                  recorder trades on
    GET  /api/system              the background jobs, data on disk, events and logs
    POST /api/system/{action}     "restart" the recorder, or download "history" now
    POST /api/client-error        the page reports a script error (written to data/logs/app.log)

The only things it changes are the reports it's asked to make, and the two background jobs
it's asked to start (`launchctl kickstart` on this project's own jobs).
"""

from __future__ import annotations

import subprocess
import threading
import time
from pathlib import Path

from fastapi import FastAPI, HTTPException
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

from polybtc import calibrate
from polybtc.app import data as reads
from polybtc.service import HISTORY, RECORD, domain, job_state

STATIC = Path(__file__).parent / "static"
STALE_AFTER = 10  # seconds: live data older than this is shown as stale


class RunRequest(BaseModel):
    kind: str = "history"
    h: str = "15m"  # the window length the report is for


class ClientError(BaseModel):
    message: str
    where: str = ""


# The reports the app can make: tab -> (module, report name). "history" and "recorded" are the
# calibration reports (calibrate.make).
REPORTS = {"strategies": ("research", "research"), "ai": ("ai", "ai"),
           "edges": ("edges", "edges"), "btc": ("btc", "btc"), "timing": ("timing", "timing"),
           "scalp": ("scalp", "scalp"), "indicators": ("indicators", "indicators"),
           "tape": ("tape", "tape"), "making": ("makerlab", "making")}
KINDS = ("history", "recorded", *REPORTS)


class Jobs:
    """Reports being made in the background, one at a time, each for one window length."""

    def __init__(self):
        self.lock = threading.Lock()
        self.running: str | None = None
        self.horizon: str | None = None
        self.started: float | None = None
        self.last_error: str | None = None
        self.finished: float | None = None

    def start(self, data: Path, kind: str, horizon: str = "15m") -> bool:
        with self.lock:
            if self.running:
                return False
            self.running, self.horizon = kind, horizon
            self.started, self.last_error = time.time(), None
        threading.Thread(target=self._make, args=(data, kind, horizon), daemon=True).start()
        return True

    def _make(self, data: Path, kind: str, horizon: str) -> None:
        import importlib

        from polybtc.split import save_report

        quiet = lambda line: None  # noqa: E731
        try:
            if kind in REPORTS:
                module_name, name = REPORTS[kind]
                module = importlib.import_module(f"polybtc.{module_name}")
                summary = module.analyze(data, say=quiet, horizon=horizon)
                text = module.render(summary) if summary else "No history."
                if summary is not None:
                    save_report(data, name, summary, text)
            else:
                name, text, summary = calibrate.make(data, recorded_days=kind == "recorded",
                                                     say=quiet, horizon=horizon)
                calibrate.save(data, name, text, summary)
        except Exception as e:  # noqa: BLE001 - shown in the app instead
            self.last_error = repr(e)[:300]
        finally:
            with self.lock:
                self.running, self.finished = None, time.time()

    def state(self) -> dict:
        return {"running": self.running, "horizon": self.horizon, "started": self.started,
                "finished": self.finished, "error": self.last_error}


def create_app(data: Path, run=subprocess.run, clock=time.time) -> FastAPI:
    """`clock` dates the "last N days" views (windows, events); tests pin it."""
    app = FastAPI(title="Poly BTC", docs_url=None, redoc_url=None)
    jobs = Jobs()
    app.state.jobs = jobs

    @app.middleware("http")
    async def no_caching(request, call_next):
        response = await call_next(request)
        response.headers["Cache-Control"] = "no-store"  # the app always shows what's on disk
        return response

    def live() -> dict | None:
        return reads.read_json(data / "live.json")

    @app.get("/")
    def index():
        return FileResponse(STATIC / "index.html")

    @app.get("/api/live")
    def get_live():
        snapshot = live()
        if snapshot is None:
            return {"missing": True, "now": time.time()}
        age = time.time() - snapshot.get("t", 0)
        return {**snapshot, "now": time.time(), "age": age, "stale": age > STALE_AFTER}

    @app.get("/api/series")
    def get_series(slug: str | None = None, h: str | None = None):
        snapshot = live() or {}
        if slug is None:
            window = (snapshot.get("windows") or {}).get(h or "5m")
            if not window:
                raise HTTPException(404, "no open window of that length yet")
            slug = window["slug"]
        bias = (snapshot.get("nowcast") or {}).get("bias") or 0.0
        series = reads.window_series(data, slug, bias)
        if "error" in series:
            raise HTTPException(404, series["error"])
        return series

    def length(h: str | None) -> str | None:
        if h is not None and h not in reads.LENGTHS:
            raise HTTPException(400, f"h must be one of {', '.join(reads.LENGTHS)}")
        return h

    @app.get("/api/windows")
    def get_windows(days: int = 2, h: str | None = None):
        return {"windows": reads.recent_windows(data, days=max(0, min(days, 7)), now=clock(),
                                                horizon=length(h))}

    @app.get("/api/paper")
    def get_paper(account: str = "model", h: str = "15m"):
        if account not in reads.ACCOUNTS:
            raise HTTPException(404, "unknown account")
        length(h)
        if account != "rewards" and h not in reads.account_lengths(account):
            raise HTTPException(404, f"the {account} account doesn't trade {h} windows")
        return reads.paper_view(data, live(), account, h)

    @app.get("/api/research")
    def get_research(h: str = "15m"):
        job = jobs.state()  # first: a job seen finished has saved its report before the read
        return {**reads.reports(data, length(h)), "job": job}

    @app.post("/api/research/run")
    def run_research(request: RunRequest):
        if request.kind not in KINDS:
            raise HTTPException(400, f"kind must be one of {', '.join(KINDS)}")
        started = jobs.start(data, request.kind, length(request.h))
        return JSONResponse({"started": started, "job": jobs.state()},
                            status_code=202 if started else 409)

    @app.get("/api/system")
    def get_system():
        now = clock()
        recorder, history = job_state(RECORD, run), job_state(HISTORY, run)
        logs = data / "logs"
        snapshot = live() or {}
        return {
            "now": now,
            "jobs": {"recorder": {"installed": recorder[0], "state": recorder[1]},
                     "history": {"installed": history[0], "state": history[1]}},
            "live_age": now - snapshot["t"] if snapshot.get("t") else None,
            "problems": snapshot.get("problems") or {},
            "stream": snapshot.get("stream"),
            "exchanges": snapshot.get("exchanges") or {},
            "coverage": reads.coverage(data),
            "events": reads.recent_events(data, now),
            "logs": {"record": reads.log_tail(logs / "record.log"),
                     "history": reads.log_tail(logs / "history.log", 20)},
        }

    @app.post("/api/system/{action}")
    def system_action(action: str):
        label = {"restart": RECORD, "history": HISTORY}.get(action)
        if label is None:
            raise HTTPException(404, "unknown action")
        flags = ["-k"] if action == "restart" else []
        result = run(["launchctl", "kickstart", *flags, f"{domain()}/{label}"],
                     capture_output=True, text=True)
        if result.returncode:
            raise HTTPException(409, (result.stderr or result.stdout or "launchctl failed")
                                .strip()[:300] + " (is the service installed? "
                                "uv run polybtc-service install)")
        return {"ok": True}

    @app.post("/api/client-error")
    def client_error(error: ClientError):
        logs = data / "logs"
        logs.mkdir(parents=True, exist_ok=True)
        with (logs / "app.log").open("a") as f:
            f.write(f"{time.strftime('%Y-%m-%d %H:%M:%S')}  page error: "
                    f"{error.message[:500]} {error.where[:200]}\n")
        return {"ok": True}

    app.mount("/static", StaticFiles(directory=STATIC), name="static")
    return app
