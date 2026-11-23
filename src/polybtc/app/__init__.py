"""Poly BTC: the bot's dashboard in a native Mac window.

    uv run polybtc-app              # opens the app
    uv run polybtc-app --browser    # or in your web browser instead
    uv run polybtc-app --install    # put "Poly BTC" in your Applications folder

It shows what the background service records and the paper trader does. Closing it doesn't
affect them. The window is the Mac's WebKit (pywebview) around a small local server
(`server.py`) that only this Mac can reach.
"""

from __future__ import annotations

import argparse
import plistlib
import shutil
import socket
import subprocess
import threading
import time
import webbrowser
from pathlib import Path

APP_NAME = "Poly BTC"
HERE = Path(__file__).parent
PROJECT = HERE.parents[2]  # src/polybtc/app -> the project folder
SIZE, SMALLEST = (1440, 940), (1120, 720)
# A fixed port: the page remembers small choices (the open page, filters) per address
PORT = 48631
BACKGROUND = "#0d0d0d"  # the window's color while the page loads, so it never flashes white


def install(applications: Path | None = None) -> Path:
    """Make a double-clickable "Poly BTC" app that opens this dashboard. It runs the project's
    own code from this folder, so it stays up to date as the code changes."""
    applications = applications or Path.home() / "Applications"
    uv = shutil.which("uv") or str(Path.home() / ".local" / "bin" / "uv")
    app = applications / f"{APP_NAME}.app"
    contents = app / "Contents"
    (contents / "MacOS").mkdir(parents=True, exist_ok=True)
    (contents / "Resources").mkdir(parents=True, exist_ok=True)
    shutil.copy(HERE / "icon.icns", contents / "Resources" / "icon.icns")
    with (contents / "Info.plist").open("wb") as f:
        plistlib.dump(
            {
                "CFBundleName": APP_NAME,
                "CFBundleDisplayName": APP_NAME,
                "CFBundleIdentifier": "com.polybtc.app",
                "CFBundleExecutable": "launch",
                "CFBundleIconFile": "icon",
                "CFBundlePackageType": "APPL",
                "CFBundleShortVersionString": "1.0",
                "LSMinimumSystemVersion": "12.0",
                "NSHighResolutionCapable": True,
                "NSRequiresAquaSystemAppearance": False,
            },
            f,
        )
    launcher = contents / "MacOS" / "launch"
    launcher.write_text(
        "#!/bin/zsh\n"
        "# Opens the Poly BTC dashboard. Made by `uv run polybtc-app --install`.\n"
        f'cd "{PROJECT}" || exit 1\n'
        "mkdir -p data/logs\n"
        f'"{uv}" sync --quiet >> data/logs/app.log 2>&1  # pick up new packages, if any\n'
        "# Python replaces this script, so macOS sees one app with one Dock icon\n"
        "exec .venv/bin/python -m polybtc.app >> data/logs/app.log 2>&1\n"
    )
    launcher.chmod(0o755)
    lsregister = Path(
        "/System/Library/Frameworks/CoreServices.framework/Frameworks/"
        "LaunchServices.framework/Support/lsregister"
    )
    if lsregister.exists():
        subprocess.run([str(lsregister), "-f", str(app)], capture_output=True)
    return app


def _look_like_an_app() -> None:
    """The app's own name and icon in the Dock and menu bar, and a dark title bar."""
    try:
        from AppKit import NSAppearance, NSApplication, NSImage
        from Foundation import NSBundle

        info = NSBundle.mainBundle().infoDictionary()
        if info is not None:
            info["CFBundleName"] = APP_NAME
        application = NSApplication.sharedApplication()
        icon = NSImage.alloc().initWithContentsOfFile_(str(HERE / "icon.png"))
        if icon is not None:
            application.setApplicationIconImage_(icon)
        application.setAppearance_(NSAppearance.appearanceNamed_("NSAppearanceNameDarkAqua"))
    except Exception:  # noqa: BLE001 - cosmetic; never stop the app over it
        pass


def _port(wanted: int = PORT) -> int:
    """The app's own port, or any free one while something else has it (a second copy)."""
    with socket.socket() as s:
        s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        try:
            s.bind(("127.0.0.1", wanted))
            return wanted
        except OSError:
            pass
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def main(argv: list[str] | None = None) -> None:
    import uvicorn

    from polybtc.app.server import create_app

    parser = argparse.ArgumentParser(description="The Poly BTC app.")
    parser.add_argument("--data", type=Path, default=PROJECT / "data")
    parser.add_argument("--browser", action="store_true", help="open in a web browser instead")
    parser.add_argument("--port", type=int, default=0, help=f"another port (default {PORT})")
    parser.add_argument("--install", action="store_true",
                        help=f'put "{APP_NAME}" in your Applications folder')
    args = parser.parse_args(argv)
    if args.install:
        app = install()
        print(f"Installed {app}. Open it from Launchpad, Spotlight or the Applications folder,")
        print("and drag it to the Dock to keep it there.")
        return

    port = args.port or _port()
    server = uvicorn.Server(uvicorn.Config(create_app(args.data.resolve()), host="127.0.0.1",
                                           port=port, log_level="warning"))
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    while not server.started:
        time.sleep(0.05)
    url = f"http://127.0.0.1:{port}/"
    print(f"{time.strftime('%Y-%m-%d %H:%M:%S')}  the app is at {url}", flush=True)

    if args.browser:
        webbrowser.open(url)
        print("Press Ctrl+C to stop.")
        try:
            thread.join()
        except KeyboardInterrupt:
            server.should_exit = True
        return

    import webview

    _look_like_an_app()
    webview.create_window(APP_NAME, url, width=SIZE[0], height=SIZE[1], min_size=SMALLEST,
                          background_color=BACKGROUND, text_select=True)
    webview.start(private_mode=False)  # so the page remembers its small choices
    server.should_exit = True
