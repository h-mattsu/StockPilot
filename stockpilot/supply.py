"""Supply and demand data from J-Quants: margin balances, short selling and investor flows.

Field names follow the J-Quants API V2 specification. These datasets need the Light plan
(investor types) or the Standard plan (the rest). Each value is used only after the time it is
published; the times below follow J-Quants' update schedule with a margin for late updates.
"""

from datetime import date, datetime, time, timedelta
from decimal import Decimal, InvalidOperation

from .market import JAPAN, MarketDataError

ENDPOINTS = {
    "margin": "/markets/margin-interest",
    "margin_alert": "/markets/margin-alert",
    "short_ratio": "/markets/short-ratio",
    "short_positions": "/markets/short-sale-report",
    "investor_types": "/equities/investor-types",
}
PUBLISHED = {  # Local time from which the day's release is used.
    "margin": time(16, 30), "margin_alert": time(17, 0), "short_ratio": time(18, 0),
    "short_positions": time(18, 0), "investor_types": time(17, 0),
}
INVESTORS = {"Frgn": "海外投資家", "Ind": "個人", "InvTr": "投資信託", "TrstBnk": "信託銀行",
             "BusCo": "事業法人", "Prop": "自己"}
REPORTING_THRESHOLD = Decimal("0.005")  # Short positions below 0.5% are not reported.
SHORT_REPORT_DAYS = 90  # reports older than this drop out, as in supply_backtest


def number(value):
    if value in (None, "", "-", "*"):
        return None
    if isinstance(value, bool):
        raise ValueError("Expected a number")
    try:
        result = Decimal(str(value))
    except InvalidOperation as err:
        raise ValueError("Expected a number") from err
    if not result.is_finite():
        raise ValueError("Expected a finite number")
    return result


def released(day, kind):
    return datetime.combine(date.fromisoformat(day), PUBLISHED[kind], JAPAN.timezone)


def add_weekdays(day, count):
    while count:
        day += timedelta(days=1)
        count -= day.weekday() < 5
    return day


def margin_available(row):
    if row.get("PubDate"):
        return released(row["PubDate"], "margin"), "published"
    # Weekly balances before 2026-09-25 carry no publication date. JPX releases them on the
    # second business day after the reference date; holidays are not removed here.
    day = add_weekdays(date.fromisoformat(row["Date"]), 2)
    return released(str(day), "margin"), "weekly_estimate"


def ratio(numerator, denominator, places="0.01"):
    if numerator is None or denominator is None or denominator <= 0:
        return None
    return (numerator / denominator).quantize(Decimal(places))


def margin(rows, cutoff, average_volume=None):
    usable = sorted((row for row in rows if margin_available(row)[0] <= cutoff), key=lambda r: r["Date"])
    if not usable:
        return dict(missing=["判断時点までに公表された信用残なし"])
    latest = usable[-1]
    reference = date.fromisoformat(latest["Date"]) - timedelta(days=28)
    earlier = [row for row in usable if date.fromisoformat(row["Date"]) <= reference]
    long, short = number(latest["LongVol"]), number(latest["ShrtVol"])
    available, basis = margin_available(latest)
    result = dict(date=latest["Date"], available_from=available, time_basis=basis,
                  issue_type={"1": "信用銘柄", "2": "貸借銘柄", "3": "その他"}.get(str(latest.get("IssType"))),
                  long_shares=long, short_shares=short, long_short_ratio=ratio(long, short),
                  long_change_4w_pct=None, short_change_4w_pct=None,
                  long_to_average_volume_days=ratio(long, average_volume, "0.1"), missing=[])
    if earlier:
        old_long, old_short = number(earlier[-1]["LongVol"]), number(earlier[-1]["ShrtVol"])
        result.update(compared_date=earlier[-1]["Date"],
                      long_change_4w_pct=ratio(100 * (long - old_long), old_long, "0.1") if long is not None and old_long else None,
                      short_change_4w_pct=ratio(100 * (short - old_short), old_short, "0.1") if short is not None and old_short else None)
    else:
        result["missing"].append("4週間前の信用残なし")
    if average_volume is None:
        result["missing"].append("平均出来高なし。買い残の出来高日数を計算できません")
    return result


def margin_alert(rows, cutoff):
    usable = sorted((row for row in rows if released(row["PubDate"], "margin_alert") <= cutoff),
                    key=lambda r: r["PubDate"])
    recent = [row for row in usable if date.fromisoformat(row["PubDate"]) > cutoff.date() - timedelta(days=30)]
    if not recent:
        return dict(designated=False, note="過去30日に日々公表銘柄の指定なし")
    latest = recent[-1]
    reasons = sorted(key for key, value in (latest.get("PubReason") or {}).items() if str(value) in ("1", "true", "True"))
    return dict(designated=True, published=latest["PubDate"], reasons=reasons,
                long_short_ratio_pct=number(latest.get("SLRatio")),
                long_to_listed_pct=number(latest.get("LongOutRatio")),
                short_to_listed_pct=number(latest.get("ShrtOutRatio")),
                regulation_class=latest.get("TSEMrgnRegCls"))


def short_ratio(rows, cutoff):
    usable = sorted((row for row in rows if released(row["Date"], "short_ratio") <= cutoff), key=lambda r: r["Date"])
    ratios = []
    for row in usable:
        short = (number(row["ShrtWithResVa"]) or 0) + (number(row["ShrtNoResVa"]) or 0)
        total = (number(row["SellExShortVa"]) or 0) + short
        if total > 0:
            ratios.append((row["Date"], 100 * short / total))
    if not ratios:
        return dict(missing=["判断時点までの業種別空売り比率なし"])
    window = [value for _, value in ratios[-20:]]
    return dict(sector=usable[-1]["S33"], date=ratios[-1][0], short_ratio_pct=ratios[-1][1].quantize(Decimal("0.1")),
                average_20_pct=(sum(window) / len(window)).quantize(Decimal("0.1")), sample=len(window),
                missing=[] if len(window) == 20 else ["20営業日に満たない平均"])


def short_positions(rows, cutoff):
    """Sum of each holder's latest reported position disclosed within the last 90 days (S3 of the replays).

    The same definition as ``supply_backtest.ShortReports`` and docs/analysis/supply-demand/protocol-v2.md, so the
    number in the input is the one the tests measured. A holder whose latest report is older than 90 days drops out.
    """
    def total(at):
        latest = {}
        for row in rows:
            if released(row["DiscDate"], "short_positions") > at:
                continue
            if date.fromisoformat(row["DiscDate"]) < at.date() - timedelta(days=SHORT_REPORT_DAYS):
                continue
            key = (row.get("SSName"), row.get("DICName"), row.get("FundName"))
            stamp = (row["DiscDate"], row["CalcDate"])
            if key not in latest or stamp >= latest[key][0]:
                latest[key] = (stamp, number(row["ShrtPosToSO"]) or Decimal(0))
        active = [value for _, value in latest.values()]
        return (100 * sum(active, Decimal(0))).quantize(Decimal("0.01")), sum(v >= REPORTING_THRESHOLD for v in active)

    current, holders = total(cutoff)
    earlier, _ = total(cutoff - timedelta(days=28))
    return dict(reported_short_pct_of_shares=current, holders=holders,
                change_4w_pp=current - earlier,
                note="公表から90日以内の報告を、報告者ごとに最新の比率で合計（検証の S3 と同じ定義）。"
                     "0.5%未満の空売りは報告対象外のため、実際の空売り残高の下限")


def investor_flows(rows, cutoff, section="TSEPrime"):
    sections = sorted({row.get("Section") for row in rows})
    usable = sorted((row for row in rows if row.get("Section") == section
                     and released(row["PubDate"], "investor_types") <= cutoff), key=lambda r: r["EnDate"])
    if not usable:
        return dict(missing=[f"{section}の投資部門別情報なし（取得した区分: {sections}）"])
    latest, recent = usable[-1], usable[-4:]
    flows = {}
    for prefix, label in INVESTORS.items():
        balance = number(latest.get(f"{prefix}Bal"))
        total = [number(row.get(f"{prefix}Bal")) for row in recent]
        flows[prefix] = dict(label=label, net_thousand_yen=balance,
                             net_4w_thousand_yen=sum(total) if None not in total else None)
    return dict(section=section, week=[latest["StDate"], latest["EnDate"]], published=latest["PubDate"],
                weeks_in_sum=len(recent), unit="千円（差引＝買い−売り）", flows=flows)


def fetch(source, kind, params):
    """Rows of one dataset, or a reason when the plan or the API does not provide it."""
    try:
        return list(source.records(ENDPOINTS[kind], params)), None
    except MarketDataError as err:
        if "HTTP 403" in str(err):
            plan = "Light" if kind == "investor_types" else "Standard"
            return [], f"{kind}: J-Quantsの契約プラン外（{plan}以上が必要）"
        return [], f"{kind}: {err}"


def fetch_all(source, code, sector, start, end):
    """Raw rows for one issue between two dates. Unavailable datasets are left out with a reason."""
    span = {"from": str(start), "to": str(end)}
    queries = {
        "margin": {"code": code, **span},
        "margin_alert": {"code": code, **span},
        "short_ratio": {"s33": sector, **span} if sector else None,
        "short_positions": {"code": code, "disc_date_from": str(start), "disc_date_to": str(end)},
        "investor_types": span,
    }
    rows, missing = {}, []
    for kind, params in queries.items():
        if params is None:
            missing.append(f"{kind}: 33業種コードなし")
            continue
        found, reason = fetch(source, kind, params)
        if reason:
            missing.append(reason)
        else:
            rows[kind] = found
    return rows, missing


def evaluate(rows, cutoff, average_volume=None):
    """Point-in-time summary of the fetched rows; only releases made by the cutoff are used."""
    readers = {
        "margin": lambda found: margin(found, cutoff, average_volume),
        "margin_alert": lambda found: margin_alert(found, cutoff),
        "short_ratio": lambda found: short_ratio(found, cutoff),
        "short_positions": lambda found: short_positions(found, cutoff),
        "investor_types": lambda found: investor_flows(found, cutoff),
    }
    result, missing = {}, []
    for kind, found in rows.items():
        try:
            result[kind] = readers[kind](found)
        except (KeyError, TypeError, ValueError) as err:
            missing.append(f"{kind}: 応答の形式を確認できません（{err}）")
            continue
        missing.extend(f"{kind}: {gap}" for gap in result[kind].get("missing", []))
    return result, missing
