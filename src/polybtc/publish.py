"""polybtc-publish: publish a cleaned copy of this project to its public GitHub repository.

This repository is private and holds everything. The public one, for showing the work, gets
what is committed at HEAD minus what is private:

- CLAUDE.md (working notes about the owner and their setup) is left out;
- the case study (CASE_STUDY.md) becomes the README, and the README becomes USAGE.md;
- the author's email address is taken out of pyproject.toml.

Then every file, and the commit message, is scanned for what must not go out: the email
addresses in this repository's history, this Mac's user name and home-folder paths,
credential-looking values, private keys, files like .env, and binary files other than the
screenshots and the app's icon. Any
hit stops the publish, before anything is sent.

Only committed files go out (`git archive HEAD`), so .env and data/, which git ignores, never
can. The public repository gets one commit per publish, with the private commit's message,
authored by the owner's GitHub no-reply address. Its history starts at the first publish: the
private history isn't copied.

usage: uv run polybtc-publish             export, scan, commit and push
       uv run polybtc-publish --dry-run   export and scan only, and say where the export is
"""

from __future__ import annotations

import argparse
import io
import json
import re
import shutil
import subprocess
import sys
import tarfile
import tempfile
from dataclasses import dataclass
from pathlib import Path

PUBLIC_REPO = "poly-btc-research-bot"
LEAVE_OUT = ("CLAUDE.md",)
CASE_STUDY = "CASE_STUDY.md"
CLONE = Path("build") / "public-repo"  # git ignores build/
BINARY_OK = (".png", ".icns")  # images, and only in these folders:
BINARY_FOLDERS = ("docs/", "src/polybtc/app/")  # screenshots, and the app's icon (icon.py)
ALLOWED_HOMES = ("/Users/someone",)  # a test's made-up home folder
PUBLIC_EMAILS = ("noreply@anthropic.com",)  # the co-author line on commits, public by design
FORBIDDEN_NAMES = re.compile(
    r"(^|/)([^/]*\.env|[^/]*\.pem|[^/]*\.key|id_rsa[^/]*|id_ed25519[^/]*|CLAUDE\.md)$")
FORBIDDEN_DIRS = ("data/", ".vscode/", ".venv/", "build/")
HOME = re.compile(r"/(?:Users|home)/[A-Za-z0-9._-]+")
CREDENTIAL = re.compile(
    r"(?i)\b[A-Z0-9_]*(?:SECRET|TOKEN|PASSWORD|API_KEY|KEY_ID|ACCESS_KEY)[A-Z0-9_]*"
    r"\s*[=:]\s*[\"']?([A-Za-z0-9+/=_\-]{16,})")
PRIVATE_KEY = re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----")
EMAIL = re.compile(r"""email\s*=\s*["']([^"']+@[^"']+)["']""")
AUTHOR_EMAIL = re.compile(r"""(\{\s*name\s*=\s*"[^"]*")\s*,\s*email\s*=\s*"[^"]*"\s*\}""")


@dataclass(frozen=True)
class Hit:
    where: str  # a file's path in the export, or "commit message"
    line: int
    rule: str

    def __str__(self) -> str:
        return f"{self.where}:{self.line}: {self.rule}"


def _git(repo: Path, *args: str) -> str:
    return subprocess.run(["git", *args], cwd=repo, check=True, capture_output=True,
                          text=True).stdout


def private_emails(repo: Path) -> set[str]:
    """Every email address that must not go out: the authors and committers of this
    repository's history, the one git is set up with, and any in pyproject.toml."""
    emails = set(_git(repo, "log", "--format=%ae%n%ce").split())
    configured = subprocess.run(["git", "config", "user.email"], cwd=repo, capture_output=True,
                                text=True).stdout.strip()
    emails.add(configured)
    pyproject = repo / "pyproject.toml"
    if pyproject.exists():
        emails |= set(EMAIL.findall(pyproject.read_text()))
    return {e.lower() for e in emails
            if "@" in e and e.lower() not in PUBLIC_EMAILS
            and not e.lower().endswith("noreply.github.com")}


def export(repo: Path, dest: Path) -> None:
    """What's committed at HEAD, made public: private notes left out, the case study as the
    README, no email address in pyproject.toml."""
    archive = subprocess.run(["git", "archive", "--format=tar", "HEAD"], cwd=repo, check=True,
                             capture_output=True).stdout
    with tarfile.open(fileobj=io.BytesIO(archive)) as tar:
        tar.extractall(dest, filter="data")
    for name in LEAVE_OUT:
        (dest / name).unlink(missing_ok=True)
    case_study = dest / CASE_STUDY
    if not case_study.exists():
        raise SystemExit(f"No {CASE_STUDY} committed: it becomes the public README.")
    if (dest / "README.md").exists():
        (dest / "README.md").rename(dest / "USAGE.md")
    case_study.rename(dest / "README.md")
    pyproject = dest / "pyproject.toml"
    if pyproject.exists():
        pyproject.write_text(AUTHOR_EMAIL.sub(r"\1 }", pyproject.read_text()))


# The public repository's own address (in the README's tests badge): its owner's login is
# public by nature, so it isn't counted as this Mac's user name
OWN_ADDRESS = re.compile(rf"github\.com/[A-Za-z0-9-]+/{PUBLIC_REPO}\b", re.IGNORECASE)


def scan_text(where: str, text: str, emails: set[str], user: str) -> list[Hit]:
    hits = []
    for number, line in enumerate(text.splitlines(), 1):
        lower = OWN_ADDRESS.sub("github.com/OWNER/" + PUBLIC_REPO, line).lower()
        if any(e in lower for e in emails):
            hits.append(Hit(where, number, "a private email address"))
        if user and re.search(rf"(?<![A-Za-z0-9]){re.escape(user.lower())}(?![A-Za-z0-9])",
                              lower):
            hits.append(Hit(where, number, "this Mac's user name"))
        for home in HOME.findall(line):
            if home not in ALLOWED_HOMES:
                hits.append(Hit(where, number, "a home-folder path"))
        if PRIVATE_KEY.search(line):
            hits.append(Hit(where, number, "a private key"))
        for value in CREDENTIAL.findall(line):
            if not re.fullmatch(r"[A-Z0-9_]+", value) and not value.lower().startswith("your"):
                hits.append(Hit(where, number, "what looks like a credential"))
    return hits


def scan(dest: Path, emails: set[str], message: str = "", user: str | None = None) -> list[Hit]:
    """Everything in the export (and the commit message) that mustn't be published."""
    user = Path.home().name if user is None else user
    hits = scan_text("commit message", message, emails, user)
    for path in sorted(p for p in dest.rglob("*") if p.is_file()):
        name = path.relative_to(dest).as_posix()
        if FORBIDDEN_NAMES.search(name) or name.startswith(FORBIDDEN_DIRS):
            hits.append(Hit(name, 0, "a file that stays private"))
            continue
        try:
            text = path.read_text()
        except UnicodeDecodeError:
            if not (name.startswith(BINARY_FOLDERS) and path.suffix in BINARY_OK):
                hits.append(Hit(name, 0, "a binary file that isn't an image of ours"))
            continue
        hits += scan_text(name, text, emails, user)
    return hits


def _sync(source: Path, clone: Path) -> None:
    """Make the clone's files exactly the export's (its .git aside)."""
    for path in clone.iterdir():
        if path.name == ".git":
            continue
        if path.is_dir():
            shutil.rmtree(path)
        else:
            path.unlink()
    shutil.copytree(source, clone, dirs_exist_ok=True)


def _github_user() -> tuple[str, str]:
    """The GitHub login and its no-reply address, from the gh command's sign-in."""
    out = subprocess.run(["gh", "api", "user"], check=True, capture_output=True,
                         text=True).stdout
    user = json.loads(out)
    return user["login"], f"{user['id']}+{user['login']}@users.noreply.github.com"


def publish(repo: Path, message: str | None = None, dry_run: bool = False,
            say=print) -> bool:
    """Export, scan, and (unless a dry run) commit and push to the public repository.
    False if the scan found something that must not go public."""
    message = message or _git(repo, "log", "-1", "--format=%B", "HEAD").strip()
    emails = private_emails(repo)
    dest = Path(tempfile.mkdtemp(prefix="polybtc-public-")) / "export"
    export(repo, dest)
    hits = scan(dest, emails, message)
    if hits:
        say("Not published. These must not go public:")
        for hit in hits:
            say(f"  {hit}")
        return False
    files = sum(1 for p in dest.rglob("*") if p.is_file())
    if dry_run:
        say(f"Clean: {files} files, nothing private found. The export is in {dest}")
        return True
    login, noreply = _github_user()
    name = _git(repo, "config", "user.name").strip()
    clone = repo / CLONE
    if not (clone / ".git").exists():
        clone.parent.mkdir(parents=True, exist_ok=True)
        subprocess.run(["gh", "repo", "clone", f"{login}/{PUBLIC_REPO}", str(clone)],
                       check=True, capture_output=True)
    _git(clone, "fetch", "origin")
    has_main = subprocess.run(["git", "rev-parse", "--verify", "-q", "origin/main"], cwd=clone,
                              capture_output=True).returncode == 0
    _git(clone, "checkout", "-q", "-B", "main", *(["origin/main"] if has_main else []))
    _sync(dest, clone)
    _git(clone, "add", "-A")
    if not _git(clone, "status", "--porcelain").strip():
        say("Nothing new to publish.")
        return True
    _git(clone, "-c", f"user.name={name}", "-c", f"user.email={noreply}", "commit", "-q",
         "-m", message)
    _git(clone, "push", "-q", "origin", "main")
    say(f"Published {files} files to https://github.com/{login}/{PUBLIC_REPO}")
    return True


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("--dry-run", action="store_true",
                        help="export and scan only: send nothing")
    parser.add_argument("--message", help="the public commit's message (default: HEAD's)")
    args = parser.parse_args(argv)
    repo = Path(_git(Path.cwd(), "rev-parse", "--show-toplevel").strip())
    if not publish(repo, args.message, args.dry_run):
        sys.exit(1)


if __name__ == "__main__":
    main()
