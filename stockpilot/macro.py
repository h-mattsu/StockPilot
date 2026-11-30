"""Latest observations in a completed US publication vintage."""
from datetime import date, timedelta
from decimal import Decimal, InvalidOperation
import json
from urllib.parse import urlencode
from zoneinfo import ZoneInfo


def macro_observations(cutoff, api_key, fetch):
    if not api_key:
        return [], ["FRED_API_KEY未設定。過去時点の為替・米国金利を取得できません"]
    vintage = cutoff.astimezone(ZoneInfo("America/Chicago")).date() - timedelta(days=1)
    items, missing = [], []
    for series, unit in (("DEXJPUS", "JPY/USD"), ("DGS10", "%"), ("DFF", "%")):
        params = dict(series_id=series, api_key=api_key, file_type="json",
                      realtime_start=vintage, realtime_end=vintage, observation_end=vintage,
                      observation_start=vintage - timedelta(days=30), sort_order="desc")
        try:
            payload = json.loads(fetch("https://api.stlouisfed.org/fred/series/observations?" + urlencode(params)))
            if payload.get("realtime_start") != str(vintage) or payload.get("realtime_end") != str(vintage):
                raise ValueError("Unexpected vintage")
            candidates = []
            for row in payload["observations"]:
                day = date.fromisoformat(row["date"])
                if day <= vintage and row["value"] != ".":
                    value = Decimal(row["value"])
                    if not value.is_finite():
                        raise ValueError("Invalid value")
                    candidates.append((day, value))
            if not candidates:
                raise ValueError("No observation")
            day, value = max(candidates)
            items.append(dict(id=f"fred:{series}:{vintage}", source=f"https://fred.stlouisfed.org/series/{series}",
                              series=series, vintage=vintage, observation_date=day, value=value, unit=unit))
        except (OSError, KeyError, TypeError, ValueError, InvalidOperation):
            # Request URLs contain the API key.
            missing.append(f"{series}: 指定版の観測値を確認できません")
    return items, missing
