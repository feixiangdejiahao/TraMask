#!/usr/bin/env python3
"""Publish the EviWeave code branch from a dedicated mirror. Preview with --dry-run."""
from __future__ import annotations

import argparse
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

WORKSPACE_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_MIRROR_DIR = WORKSPACE_ROOT / ".public_eviweave"
DEFAULT_REMOTE_URL = "https://github.com/feixiangdejiahao/TraMask.git"
DEFAULT_BRANCH = "eviweave"
MAX_FILE_BYTES = 50 * 1024 * 1024
SYNC_ROOT_FILES = ["AGENTS.md", "README.md", "requirements.txt", "requirements.lock.txt", "pytest.ini", "package.json",
                   "research/condition_selection_20261214/deepseek/checks/replay.py"]
SYNC_FULL_DIRS = ["src/eviweave", "eval_harness", "tests", "scripts", "experiments",
                  "research/construct_review_20261212", "research/v6_host_graft_20261206"]
CODE_SUFFIXES = {".py", ".go", ".cjs", ".js", ".ts", ".sh", ".rs"}

EXCLUDED_DIR_NAMES = {
    "results", "vendor", "__pycache__",
    ".pytest_cache",
    ".ruff_cache",
    ".git",
    ".venv",
    "node_modules",
    ".aws",
    ".cache",
}

EXCLUDED_FILE_SUFFIXES = (".pyc", ".pyo", ".pyd", ".tar", ".tar.gz", ".tgz", ".zip")

FORBIDDEN_FILENAMES = {
    ".env",
    "id_rsa",
    "id_ed25519",
    "credentials.json",
}

SECRET_PATTERNS = [
    ("GitHub classic PAT", re.compile(r"\bghp_[A-Za-z0-9]{20,}\b")),
    ("GitHub fine-grained PAT", re.compile(r"\bgithub_pat_[A-Za-z0-9_]{20,}\b")),
    ("AWS Access Key", re.compile(r"\bAKIA[0-9A-Z]{16}\b")),
    ("Google API Key", re.compile(r"\bAIza[0-9A-Za-z_-]{35}\b")),
    ("OpenAI/Anthropic/DeepSeek Secret Key", re.compile(r"(?<![A-Za-z0-9_-])sk-(?:proj-|ant-)?[A-Za-z0-9_-]{24,}\b")),
    ("Private Key Header", re.compile(r"-----BEGIN (?:RSA |OPENSSH |EC )?PRIVATE KEY-----")),
]

MIRROR_GITIGNORE = """\
/results/
/data/
/vendor/
/node_modules/
/.public_eviweave/
# Python
__pycache__/
*.py[cod]
.pytest_cache/
.ruff_cache/
.venv/

# Secrets & local tooling
.env
.env.*
.aws/
.vscode/

# Large archives
*.tar
*.tar.gz
*.tgz
*.zip
"""


def run(cmd: list[str], cwd: Path, check: bool = True, capture: bool = False) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        cmd,
        cwd=str(cwd),
        check=check,
        text=True,
        capture_output=capture,
    )


def should_skip_file(rel: Path) -> bool:
    if any(part in EXCLUDED_DIR_NAMES for part in rel.parts):
        return True
    name = rel.name
    if name in FORBIDDEN_FILENAMES or name.startswith(".env."):
        return True
    if any(name.endswith(sfx) for sfx in EXCLUDED_FILE_SUFFIXES):
        return True
    return False


def collect_whitelist(root: Path) -> list[Path]:
    """Return sorted relative file paths to mirror into the clean repository."""
    selected: set[Path] = set()

    for rel_str in SYNC_ROOT_FILES:
        p = root / rel_str
        if p.is_file():
            rel = p.relative_to(root)
            if not should_skip_file(rel):
                selected.add(rel)

    for dir_str in SYNC_FULL_DIRS:
        base = root / dir_str
        if not base.is_dir():
            continue
        for dp, dns, fns in os.walk(base):
            dns[:] = [d for d in dns if d not in EXCLUDED_DIR_NAMES]
            for fn in fns:
                fp = Path(dp) / fn
                if fp.is_symlink() or not fp.is_file():
                    continue
                rel = fp.relative_to(root)
                if should_skip_file(rel):
                    continue
                if (rel.suffix in CODE_SUFFIXES or
                    (dir_str == "src/eviweave" and rel.suffix == ".md") or
                    rel == Path("eval_harness/README.md") or
                    (rel.parent == Path("eval_harness/configs") and rel.suffix == ".yaml") or
                    (rel.is_relative_to("tests/fixtures") and rel.suffix in {".json", ".txt"}) or
                    rel == Path("experiments/baselines/catalog.json")):
                    selected.add(rel)
    return sorted(selected)


def audit_files(root: Path, rel_files: list[Path]) -> None:
    """Fail fast if any file exceeds size limit, matches forbidden names, or contains secrets."""
    oversized: list[tuple[int, Path]] = []
    secret_hits: list[tuple[Path, str]] = []

    for rel in rel_files:
        fp = root / rel
        size = fp.stat().st_size
        if size > MAX_FILE_BYTES:
            oversized.append((size, rel))
        if rel.name in FORBIDDEN_FILENAMES or rel.name.startswith(".env") or ".aws" in rel.parts:
            raise RuntimeError(f"Refusing to sync sensitive path: {rel}")

        # Scan text-like files up to 10 MB for accidental credentials
        if size <= 10 * 1024 * 1024 and fp.suffix not in (".png", ".jpg", ".jpeg", ".gif", ".pdf", ".gz", ".woff", ".woff2"):
            raw = fp.read_bytes()
            if b"\x00" in raw[:4096]:
                continue
            text = raw.decode("utf-8", errors="ignore")
            for label, pat in SECRET_PATTERNS:
                if pat.search(text):
                    secret_hits.append((rel, label))

    if oversized:
        details = "\n".join(f"  {sz / 1024 / 1024:.2f} MB  {p}" for sz, p in oversized)
        raise RuntimeError(f"Found files exceeding {MAX_FILE_BYTES // (1024 * 1024)} MB limit:\n{details}")

    if secret_hits:
        details = "\n".join(f"  {p}: {label}" for p, label in secret_hits)
        raise RuntimeError(f"Potential secrets detected; aborting sync:\n{details}")


def ensure_mirror_repo(mirror_dir: Path, remote_url: str, branch: str, pull: bool) -> None:
    if (mirror_dir / ".git").is_dir():
        run(["git", "remote", "set-url", "origin", remote_url], cwd=mirror_dir)
        if pull:
            ls = run(["git", "ls-remote", "--heads", "origin", branch], cwd=mirror_dir, capture=True)
            if ls.stdout.strip():
                run(["git", "pull", "--ff-only", "origin", branch], cwd=mirror_dir)
        return

    mirror_dir.mkdir(parents=True)
    if pull:
        ls = run(["git", "ls-remote", "--heads", remote_url, branch], cwd=WORKSPACE_ROOT, capture=True)
        if ls.stdout.strip():
            run(["git", "clone", "--single-branch", "--branch", branch, remote_url, str(mirror_dir)], cwd=WORKSPACE_ROOT)
            return
    run(["git", "init", "-b", branch], cwd=mirror_dir)
    run(["git", "remote", "add", "origin", remote_url], cwd=mirror_dir)


def sync_to_mirror(root: Path, mirror_dir: Path, rel_files: list[Path]) -> tuple[int, int, int]:
    """Copy whitelisted files and prune stale files from mirror_dir."""
    expected = set(rel_files)
    expected.add(Path(".gitignore"))

    # Remove files in mirror no longer in whitelist
    removed = 0
    tracked = run(["git", "ls-files", "-z"], cwd=mirror_dir, capture=True).stdout
    for name in tracked.split("\0"):
        if name and Path(name) not in expected:
            (mirror_dir / name).unlink()
            removed += 1

    # Write clean .gitignore for the release repo
    gitignore_path = mirror_dir / ".gitignore"
    if not gitignore_path.exists() or gitignore_path.read_text(encoding="utf-8") != MIRROR_GITIGNORE:
        gitignore_path.write_text(MIRROR_GITIGNORE, encoding="utf-8")

    # Copy changed/new files
    copied = 0
    total_bytes = 0
    for rel in rel_files:
        src = root / rel
        dst = mirror_dir / rel
        dst.parent.mkdir(parents=True, exist_ok=True)
        sz = src.stat().st_size
        total_bytes += sz
        if not dst.exists() or dst.stat().st_size != sz or src.read_bytes() != dst.read_bytes():
            shutil.copy2(src, dst)
            copied += 1

    return copied, removed, total_bytes


def main() -> int:
    parser = argparse.ArgumentParser(description="Sync EviWeave release subset to clean Git mirror.")
    parser.add_argument("--mirror", type=Path, default=DEFAULT_MIRROR_DIR, help="Path to clean Git mirror directory")
    parser.add_argument("--remote", default=DEFAULT_REMOTE_URL, help="Target Git remote URL")
    parser.add_argument("--branch", default=DEFAULT_BRANCH, help="Target branch name")
    parser.add_argument("-m", "--message", default="", help="Commit message")
    parser.add_argument("--push", action="store_true", help="Push commit to remote after committing")
    parser.add_argument("--dry-run", action="store_true", help="List audited files without modifying the mirror")
    parser.add_argument("--no-pull", action="store_true", help="Skip git pull before syncing")
    args = parser.parse_args()

    rel_files = collect_whitelist(WORKSPACE_ROOT)
    print(f"[1/4] Whitelisted {len(rel_files)} files from {WORKSPACE_ROOT}")

    audit_files(WORKSPACE_ROOT, rel_files)
    print(f"[2/4] Safety audit passed (no files > {MAX_FILE_BYTES // (1024 * 1024)} MB, no detected secrets)")

    if args.dry_run:
        print(*rel_files, sep="\n")
        return 0
    ensure_mirror_repo(args.mirror, args.remote, args.branch, pull=not args.no_pull)
    copied, removed, total_bytes = sync_to_mirror(WORKSPACE_ROOT, args.mirror, rel_files)
    print(
        f"[3/4] Mirror synced at {args.mirror}: "
        f"{len(rel_files)} files, {total_bytes / 1024 / 1024:.2f} MB total "
        f"({copied} copied/updated, {removed} pruned)"
    )

    status = run(["git", "status", "--short"], cwd=args.mirror, capture=True).stdout.strip()
    if not status:
        print("[4/4] Mirror is already up to date; nothing to commit.")
        return 0

    lines = status.splitlines()
    print(f"[4/4] Pending changes in mirror: {len(lines)} paths")
    for line in lines[:25]:
        print("  " + line)
    if len(lines) > 25:
        print(f"  ... ({len(lines) - 25} more paths)")

    if not args.message:
        raise RuntimeError("Commit message (-m) is required unless --dry-run is specified.")

    run(["git", "add", "-u"], cwd=args.mirror)
    run(["git", "add", "--", ".gitignore", *map(str, rel_files)], cwd=args.mirror)
    run(["git", "commit", "-m", args.message], cwd=args.mirror)

    if args.push:
        run(["git", "push", "-u", "origin", args.branch], cwd=args.mirror)
        print(f"Pushed cleanly to {args.remote} ({args.branch}).")

    return 0


if __name__ == "__main__":
    sys.exit(main())
