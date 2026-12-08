"""Where a ledger file was first recorded in git, and whether the file on disk is still that original.

A ledger file is fixed once. Its original is the blob of the commit that first added it, so a later edit, deletion
or rewrite on disk is found by comparing bytes, independent of any hash the file itself carries. The commit time of
that first commit is an independent record of when the file existed (the file's own timestamps are not).

Days fixed before the ledgers moved to the records repository (2026-12-05) were first committed to the code
repository; ``LEGACY_ORIGINS`` names those commits. Every other day must have its original in the repository that
holds the ledger.
"""

from datetime import datetime
from pathlib import Path
import subprocess

CODE_REPO = Path(__file__).resolve().parents[1]
# (ledger version, date): code-repository commit that first added the day, and the folder it used there.
LEGACY_ORIGINS = {
    ("forward-ledger-v1", "2026-12-01"): ("938d33a", "docs/forward"),
    ("forward-ledger-v1", "2026-12-02"): ("7f3cafa", "docs/forward"),
    ("forward-ledger-v1", "2026-12-04"): ("3aada17", "docs/forward"),
    ("forward-ledger-v2", "2026-12-04"): ("3aada17", "docs/forward-v2"),
}


def _git(cwd, *args):
    return subprocess.run(["git", *args], cwd=cwd, capture_output=True)


def toplevel(path):
    """The git work tree that contains ``path`` (symlinks resolved), or None."""
    path = Path(path).resolve()
    folder = path if path.is_dir() else path.parent
    while not folder.exists():
        folder = folder.parent
    run = _git(folder, "rev-parse", "--show-toplevel")
    return Path(run.stdout.decode().strip()) if run.returncode == 0 else None


def _commit_time(repo, commit):
    run = _git(repo, "show", "-s", "--format=%cI", commit)
    return datetime.fromisoformat(run.stdout.decode().strip()) if run.returncode == 0 else None


def _blob(repo, commit, rel):
    run = _git(repo, "show", f"{commit}:{rel}")
    return run.stdout if run.returncode == 0 else None


def first_added(repo, rel):
    """(commit, commit time) of the first commit that added ``rel``, or None when it was never committed."""
    run = _git(repo, "log", "--diff-filter=A", "--format=%H", "--reverse", "--", rel)
    commits = run.stdout.decode().split()
    if run.returncode or not commits:
        return None
    return commits[0], _commit_time(repo, commits[0])


def tracked_names(folder):
    """Names of the files of ``folder`` that git holds at HEAD, or None when the folder is not in a repository."""
    folder = Path(folder).resolve()
    repo = toplevel(folder)
    if repo is None:
        return None
    rel_folder = folder.relative_to(repo).as_posix()
    run = _git(repo, "ls-tree", "-r", "--name-only", "HEAD", "--", rel_folder + "/")
    return {Path(p).name for p in run.stdout.decode().split()} if run.returncode == 0 else set()


def tracked_days(ledger):
    """Day folder names under ``ledger`` that git holds at HEAD (empty when not in a repository)."""
    ledger = Path(ledger).resolve() if Path(ledger).exists() else Path(ledger)
    repo = toplevel(ledger)
    if repo is None:
        return set()
    rel = ledger.resolve().relative_to(repo).as_posix()
    run = _git(repo, "ls-tree", "-d", "--name-only", "HEAD", "--", rel + "/")
    return {Path(p).name for p in run.stdout.decode().split()} if run.returncode == 0 else set()


def day_originals(folder, ledger_version, day):
    """Per ledger file of one day folder: its original, or None when git cannot tell (not in a repository).

    Returns ``{name: dict(source, commit, recorded_at, original)}`` for every file that has an original, plus the
    names tracked at HEAD (so a deleted file is found too) under ``"_tracked"``."""
    folder = Path(folder).resolve()
    repo = toplevel(folder)
    if repo is None:
        return None
    rel_folder = folder.relative_to(repo).as_posix()
    tracked = _git(repo, "ls-tree", "-r", "--name-only", "HEAD", "--", rel_folder + "/")
    names = {Path(p).name for p in tracked.stdout.decode().split()} if tracked.returncode == 0 else set()
    out = {"_tracked": names}
    legacy = LEGACY_ORIGINS.get((ledger_version, str(day)))
    if legacy and _git(CODE_REPO, "cat-file", "-e", f"{legacy[0]}^{{commit}}").returncode:
        raise ValueError(f"{day}: 原本不足。旧形式の原本のコミット {legacy[0]} がコードのリポジトリにありません"
                         "（浅い clone などでは取得してから照合する）")
    candidates = names | {p.name for p in folder.glob("*.json")}
    for name in sorted(candidates):
        if legacy:
            commit, prefix = legacy
            original = _blob(CODE_REPO, commit, f"{prefix}/ledger/{day}/{name}")
            if original is not None:
                out[name] = dict(source=f"code:{commit}", commit=commit, recorded_at=_commit_time(CODE_REPO, commit),
                                 original=original)
            continue
        found = first_added(repo, f"{rel_folder}/{name}")
        if found:
            commit, when = found
            out[name] = dict(source=f"records:{commit[:7]}", commit=commit, recorded_at=when,
                             original=_blob(repo, commit, f"{rel_folder}/{name}"))
    return out
