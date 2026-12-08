"""Publishing ledger files so that a reader sees either nothing or the whole file.

The text goes to a temporary file in the same folder, is flushed to disk, and only then appears under its name:
``os.replace`` for files that may be rewritten, ``os.link`` for files that are fixed once (it fails when the name
already exists, so two runs of the same day cannot both publish). The folder is synced after the rename, so the
new name itself survives a crash. A run killed half way can leave a hidden ``.<name>.*.tmp`` file, never a
truncated ledger file; ``leftovers`` finds such files for the daily run to remove.
"""

import os
from pathlib import Path
import tempfile


def publish(path, text, exclusive=False):
    # Write where a symlink points (docs/forward/scorecard.json lives in records/), never over the link itself.
    path = Path(os.path.realpath(path))
    path.parent.mkdir(parents=True, exist_ok=True)
    handle, temporary = tempfile.mkstemp(prefix=f".{path.name}.", suffix=".tmp", dir=path.parent)
    try:
        with os.fdopen(handle, "w", encoding="utf-8") as out:
            out.write(text)
            out.flush()
            os.fsync(out.fileno())
        if exclusive:
            try:
                os.link(temporary, path)
            except FileExistsError:
                raise ValueError(f"{path} は作成済みです。固定したファイルは上書きしません") from None
        else:
            os.replace(temporary, path)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)
    sync_folder(path.parent)
    return path


def sync_folder(folder):
    handle = os.open(folder, os.O_RDONLY)
    try:
        os.fsync(handle)
    finally:
        os.close(handle)


def leftovers(folder):
    """Temporary files ``publish`` leaves when it is killed between writing and renaming."""
    folder = Path(folder)
    return sorted(folder.glob(".*.tmp")) if folder.exists() else []
