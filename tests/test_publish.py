import subprocess

from polybtc.publish import export, private_emails, scan

EMAIL = "someone.private@example.com"
# What the scan must catch, put together here so this file holds none of it literally (the
# publish scans this file too)
FAKE_SECRET = "c2VjcmV0" * 3
FAKE_KEY = "sk_live_" + "0123456789abcdef"
FAKE_HOME = "/" + "Users/alex/Projects/x"
FAKE_PEM = "-----BEGIN OPENSSH " + "PRIVATE KEY-----"


def git(repo, *args):
    subprocess.run(["git", *args], cwd=repo, check=True, capture_output=True)


def make_repo(tmp_path):
    """A small private repository: the case study, private notes, an author's email, an image,
    and a .env that git ignores."""
    repo = tmp_path / "private"
    (repo / "src").mkdir(parents=True)
    (repo / "docs").mkdir()
    (repo / "README.md").write_text("# How to run it\n")
    (repo / "CASE_STUDY.md").write_text("# The case study\n")
    (repo / "CLAUDE.md").write_text("Notes about the owner.\n")
    (repo / "pyproject.toml").write_text(
        'authors = [\n    { name = "Some One", email = "' + EMAIL + '" }\n]\n')
    (repo / "src" / "app.py").write_text('KEY_VAR = "POLYMARKET_US_SECRET_KEY"\n')
    (repo / "docs" / "shot.png").write_bytes(b"\x89PNG\r\n\x1a\n\xff\xfe")
    (repo / ".gitignore").write_text(".env\n")
    (repo / ".env").write_text(f"POLYMARKET_US_SECRET_KEY={FAKE_SECRET}\n")
    git(repo, "init", "-q")
    git(repo, "add", "-A")
    git(repo, "-c", "user.name=Some One", "-c", f"user.email={EMAIL}", "commit", "-q",
        "-m", "First")
    return repo


def test_the_export_leaves_out_what_is_private(tmp_path):
    repo = make_repo(tmp_path)
    dest = tmp_path / "export"
    export(repo, dest)
    assert (dest / "README.md").read_text() == "# The case study\n"
    assert (dest / "USAGE.md").read_text() == "# How to run it\n"
    assert not (dest / "CLAUDE.md").exists() and not (dest / ".env").exists()
    assert (dest / "pyproject.toml").read_text() == 'authors = [\n    { name = "Some One" }\n]\n'
    assert EMAIL in private_emails(repo)
    assert scan(dest, private_emails(repo), "First", user="someone") == []


def test_the_scan_stops_anything_private(tmp_path):
    repo = make_repo(tmp_path)
    dest = tmp_path / "export"
    export(repo, dest)
    (dest / "src" / "leak.py").write_text(
        f'OWNER = "{EMAIL}"\n'
        'PATH = "/Users/someone/ok"  # the tests\' made-up home is fine\n'
        f'DATA = "{FAKE_HOME}"\n'
        f'API_KEY = "{FAKE_KEY}"\n'
        f'{FAKE_PEM}\n'
        'print("hello from alex")\n'
        '[badge](https://github.com/Alex/poly-btc-research-bot/actions)\n')
    (dest / "secret.env").write_text("x\n")
    (dest / "src" / "blob.bin").write_bytes(b"\xff\xfe\x00")
    hits = scan(dest, private_emails(repo), f"Commit by {EMAIL}", user="alex")
    found = {(h.where, h.line, h.rule) for h in hits}
    assert ("commit message", 1, "a private email address") in found
    assert ("src/leak.py", 1, "a private email address") in found
    assert ("src/leak.py", 3, "a home-folder path") in found
    assert ("src/leak.py", 4, "what looks like a credential") in found
    assert ("src/leak.py", 5, "a private key") in found
    assert ("src/leak.py", 6, "this Mac's user name") in found
    assert not any(h.line in (2, 7) for h in hits if h.where == "src/leak.py")  # allowed
    assert ("secret.env", 0, "a file that stays private") in found
    assert ("src/blob.bin", 0, "a binary file that isn't an image of ours") in found
