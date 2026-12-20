"""Local copy of every issue's one-minute bars (J-Quants add-on 「株価 分足・ティック」, the last two years).

The bulk files are kept as they come (``<root>/<name>.csv.gz``): one per past month, one per session of the current
month. Prices are as traded that day, not adjusted for later splits. A saved file is not fetched again, and the daily
files of a month are dropped once its monthly file is saved.
"""

from concurrent.futures import ThreadPoolExecutor
import gzip
from pathlib import Path
import shutil
from urllib.request import urlopen

ENDPOINT = "/equities/bars/minute"


def wanted(files, root):
    """The listed files not saved yet, without the daily files of a month whose monthly file is listed."""
    names = {f["Key"]: Path(f["Key"]).name for f in files}
    months = {n[:-7][-6:] for n in names.values() if len(n[:-7].rsplit("_", 1)[1]) == 6}
    return {k: n for k, n in names.items() if not (Path(root) / n).exists()
            and not (len(n[:-7].rsplit("_", 1)[1]) == 8 and n[:-7].rsplit("_", 1)[1][:6] in months)}


def save(url, path):
    part = path.with_suffix(".part")
    with urlopen(url, timeout=120) as answer, open(part, "wb") as out:
        shutil.copyfileobj(answer, out, 1 << 20)
    with gzip.open(part, "rb") as stream:  # a cut download fails here and is not kept
        while stream.read(1 << 24):
            pass
    part.replace(path)


def fetch(get, root, log=print, workers=4):
    """``get(path, params)`` returns the decoded answer of one J-Quants request. Returns the number of new files."""
    root = Path(root)
    root.mkdir(parents=True, exist_ok=True)
    files = wanted(get("/bulk/list", {"endpoint": ENDPOINT})["data"], root)

    def one(item):
        key, name = item
        save(get("/bulk/get", {"key": key})["url"], root / name)
        log(name)

    with ThreadPoolExecutor(workers) as pool:
        list(pool.map(one, sorted(files.items())))
    for path in root.glob("*_????????.csv.gz"):
        if (root / f"{path.name[:-9]}.csv.gz").exists():
            path.unlink()
    return len(files)


def rows(path, keys):
    """``{(date, code): [(time, open, high, low, close, volume), ...]}`` of one file for the wanted ``keys``."""
    wanted_heads = {f"{d},{c}" for d, c in keys}
    out = {}
    with gzip.open(path, "rt", encoding="ascii") as stream:
        next(stream)
        for line in stream:  # 2026-12-18,09:00,13010,4575,...
            if line[:11] + line[17:22] not in wanted_heads:
                continue
            f = line.rstrip("\n").split(",")
            out.setdefault((f[0], f[2]), []).append((f[1], *(float(v) for v in f[3:8])))
    for bars in out.values():
        bars.sort()
    return out
