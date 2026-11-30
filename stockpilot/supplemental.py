"""Apply publication cutoffs and compare saved supplemental evidence."""

from datetime import date, datetime, time, timedelta
from hashlib import sha256
import json
import re
from urllib.parse import urlsplit

from .market import JAPAN


def select_materials(manifest, code, cutoff):
    if manifest["code"] != code or not isinstance(manifest["items"], list):
        raise ValueError("資料ファイルの銘柄コード・形式を確認してください")
    items = []
    seen = set()
    for row in manifest["items"]:
        identifier = row["id"]
        url = urlsplit(row["url"])
        if not isinstance(identifier, str) or not re.fullmatch(r"[a-zA-Z0-9_-]+", identifier):
            raise ValueError("資料IDに英数字・ハイフン・アンダースコアを指定してください")
        if identifier in seen or url.scheme != "https" or not url.hostname:
            raise ValueError("重複した資料IDまたは無効な出典URL")
        seen.add(identifier)
        stamp = row["published"]
        if re.fullmatch(r"\d{4}-\d{2}-\d{2}", stamp):
            # The date is the Japanese publication date. Use the next midnight.
            available = datetime.combine(date.fromisoformat(stamp) + timedelta(days=1),
                                         time.min, JAPAN.timezone)
        else:
            available = datetime.fromisoformat(stamp)
            if available.utcoffset() is None:
                raise ValueError("公表日時にはタイムゾーンが必要です")
        if available > cutoff:
            continue
        if not all(isinstance(row[k], str) and row[k].strip() for k in ("title", "note")):
            raise ValueError("資料名・確認した内容を記載してください")
        corrects = row.get("corrects", [])
        if not isinstance(corrects, list) or any(
            not isinstance(ref, str) or not re.fullmatch(r"supplement:[a-zA-Z0-9_-]+", ref)
            for ref in corrects
        ):
            raise ValueError("訂正元には supplemental ID を指定してください")
        version = sha256(json.dumps(row, sort_keys=True, ensure_ascii=False).encode()).hexdigest()
        items.append(dict(id=f"supplement:{identifier}", source=row["url"], published=stamp,
                          available_from=str(available), title=row["title"], note=row["note"],
                          corrects=corrects, version_sha256=version,
                          time_basis="user-supplied source and publication metadata"))
    return items, []


def changes(previous, current, code, cutoff):
    previous_cutoff = datetime.fromisoformat(previous["as_of"])
    if previous["code"] != code or previous_cutoff.utcoffset() is None or previous_cutoff >= cutoff:
        raise ValueError("比較には同じ銘柄の、より前の判断日時のJSONを指定してください")

    old = {i["id"]: i["version_sha256"] for i in previous["sources"].get(
        "supplemental_materials", {}).get("items", [])}
    new = {i["id"]: i["version_sha256"] for i in current}
    return {
        "previous_as_of": previous["as_of"],
        "added": sorted(new.keys() - old.keys()),
        "changed": sorted(k for k in new.keys() & old.keys() if new[k] != old[k]),
        "absent": sorted(old.keys() - new.keys()),
    }
