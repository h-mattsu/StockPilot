"""Reconstruct one issue's public evidence at an explicit decision time."""

from datetime import date, datetime, timedelta
from decimal import Decimal
from hashlib import sha256
from io import BytesIO
from http.cookiejar import CookieJar
from functools import partial
import re
from unicodedata import normalize
from urllib.parse import urljoin
from urllib.request import HTTPCookieProcessor, build_opener, urlopen

from bs4 import BeautifulSoup, Comment
from pypdf import PdfReader
from pypdf.errors import DependencyError, PyPdfError
import pypdfium2 as pdfium

from .company_news import listed_company_archive, mufg_releases, tdnet, with_excerpts
from .policy_news import DEFAULT_QUERIES, policy_news
from .macro import macro_observations
from .financial_facts import read_summary
from .market import JAPAN, MarketDataError
from .supplemental import changes, select_materials
from .supply import ENDPOINTS
from .valuation import snapshot


def download(url, *, open_request=urlopen):
    with open_request(url, timeout=15) as response:
        data = response.read(15_000_001)
    if len(data) > 15_000_000:
        raise ValueError("Source exceeded download limit")
    return data


def prices(source, code, cutoff):
    day = cutoff.date()
    end = day if JAPAN.available_from(day) <= cutoff else day - timedelta(days=1)
    start = end - timedelta(days=110)
    calendar = source.calendar(start, end, timeout=90)
    if any(start + timedelta(days=i) not in calendar for i in range((end-start).days+1)):
        raise MarketDataError("Incomplete trading calendar")
    sessions = sorted(d for d, trading in calendar.items() if start <= d <= end and trading)
    if not sessions:
        return [], ["No trading sessions in the requested interval"]
    latest = sessions[-1]
    bars = source.history(code, sessions[-min(len(sessions), 61)], latest, timeout=90)
    bar = bars.get(latest)
    if bar is None or bar.close is None or bar.close <= 0:
        return [], [f"Closing price unavailable for {latest}"]
    item = dict(id=f"price:{code}:{latest}", source="J-Quants /equities/bars/daily",
                trade_date=latest, published_at=JAPAN.available_from(latest),
                time_basis="estimated daily availability", close_yen=bar.close,
                volume=bar.volume, turnover_yen=bar.turnover)
    missing = [name for name in ("volume", "turnover_yen") if item[name] is None]
    recent = sessions[-20:]
    volumes = [bars[d].volume for d in recent if d in bars and bars[d].volume is not None]
    # Unadjusted shares: withheld if a split falls inside the window.
    unsplit = all(bars[d].adjustment_factor == 1 for d in recent[1:] if d in bars)
    item["average_volume_20_sessions"] = (
        (sum(volumes) / len(volumes)).quantize(Decimal(1)) if len(volumes) == 20 and unsplit else None)
    for n in (20, 60):
        window = sessions[-(n+1):]
        base = bars.get(window[0])
        adjusted = base.close if base else None
        for d in window[1:]:
            factor = bars[d].adjustment_factor if d in bars else None
            if not factor or factor <= 0 or not adjusted:
                adjusted = None
                break
            adjusted *= factor
        key = f"return_{n}_sessions_pct"
        item[key] = None
        if len(window) == n+1 and adjusted and adjusted > 0:
            item[key] = (100 * (bar.close / adjusted - 1)).quantize(Decimal("0.001"))
        else:
            missing.append(key)
    return [item], missing


def benchmark_prices(source, codes, cutoff, reference):
    if not reference:
        return [], ["比較対象の株価がありません"]
    items, missing = [], []
    for benchmark in codes:
        try:
            rows, gaps = prices(source, benchmark, cutoff)
            missing.extend(f"{benchmark}: {gap}" for gap in gaps)
            if not rows:
                continue
            row = rows[0]
            row["id"] = f"benchmark:{benchmark}:{row['trade_date']}"
            row["code"] = benchmark
            row["compared_price_id"] = reference["id"]
            for days in (20, 60):
                key = f"return_{days}_sessions_pct"
                stock, base = reference[key], row[key]
                row[f"stock_minus_benchmark_{days}_pp"] = (
                    stock - base if row["trade_date"] == reference["trade_date"]
                    and stock is not None and base is not None else None
                )
            items.append(row)
        except (MarketDataError, OSError, ValueError) as err:
            missing.append(f"{benchmark}: {err}")
    return items, missing


def fundamentals(source, code, cutoff, reference):
    """Valuation, guidance progress and event estimates from summaries published by the cutoff."""
    if not reference:
        return [], ["判断時点の株価がないため割安度を計算できません"]
    trade_date = reference["trade_date"]
    bars = source.history(code, trade_date - timedelta(days=400), trade_date, timeout=90)
    factors = {day: bar.adjustment_factor for day, bar in bars.items() if bar.adjustment_factor}
    items, missing = [], []
    try:
        # The exchange calendar is published about a year ahead; it makes the ex-date exact.
        ahead = source.calendar(cutoff.date(), cutoff.date() + timedelta(days=400), timeout=30)
        sessions = sorted(day for day, trading in ahead.items() if trading)
    except (MarketDataError, OSError) as err:
        sessions = None
        missing.append(f"dividend: 取引カレンダーを取得できず、権利落ち日は平日だけで推定: {err}")
    snap = snapshot(source.disclosures(code), cutoff, reference["close_yen"], cutoff.date(), factors, sessions)
    basis = dict(source="J-Quants /fins/summary・/equities/bars/daily",
                 time_basis="判断日時までに公表された財務サマリーから計算")
    for key, identifier in (("valuation", f"valuation:{code}:{trade_date}"),
                            ("progress", f"progress:{code}:{snap['progress'].get('disclosure')}"),
                            ("earnings", f"earnings_estimate:{code}:{cutoff.date()}"),
                            ("dividend", f"dividend_estimate:{code}:{cutoff.date()}")):
        value = snap[key]
        missing.extend(f"{key}: {gap}" for gap in value.get("missing", []))
        if key == "progress" and not value.get("disclosure"):
            continue
        if key in ("earnings", "dividend") and not (value.get("estimated_date") or value.get("estimated_ex_date")):
            continue
        items.append(dict(id=identifier, kind=key, **basis, **value))
    return items, missing


def supply_demand(source, code, cutoff, reference):
    from .supply import evaluate, fetch_all

    day = reference["trade_date"] if reference else cutoff.date()
    issue = source.issues(day).get(code)
    rows, unavailable = fetch_all(source, code, issue.sector if issue else None,
                                  cutoff.date() - timedelta(days=120), cutoff.date())
    summary, gaps = evaluate(rows, cutoff, reference.get("average_volume_20_sessions") if reference else None)
    # A summary may carry its own time_basis (margin: weekly_estimate); it overrides the default.
    items = [dict(id=f"supply:{code}:{cutoff.date()}:{kind}", kind=kind, source=f"J-Quants {ENDPOINTS[kind]}",
                  **{"time_basis": "J-Quantsの更新時刻に余裕を加えた時刻以降に使用", **value})
             for kind, value in summary.items()]
    return items, unavailable + gaps


def overseas(cutoff, fetch):
    from .overseas import FRED_CSV, context, dataset

    items, missing = context(dataset(fetch, cutoff.date() - timedelta(days=30), cutoff.date()), cutoff)
    return [dict(id=f"us_market:{series}:{value['date']}", series=series, source=f"{FRED_CSV}id={series}",
                 time_basis="市場の時刻（FREDの公表はこれより後。当時の気配値の代わりに使用）", **value)
            for series, value in items.items()], missing


def disclosures(source, code, cutoff, fetch):
    rows = sorted((row for row in source.disclosures(code) if row.published_at <= cutoff),
                  key=lambda row: (row.published_at, row.number))
    statements = [r for r in rows if "FinancialStatements" in r.document_type]
    if not statements:
        return [], ["Latest financial statement unavailable"]
    latest = max(statements, key=lambda r: (r.period_end or date.min, r.published_at))
    first = min(r.published_at for r in statements
                if (r.period_end, r.document_type) == (latest.period_end, latest.document_type))
    items, missing = [], []
    for row in rows:
        if row.published_at < first:
            continue
        if not re.fullmatch(r"[0-9]+", row.number):
            missing.append("Invalid disclosure number")
            continue
        url = f"https://www2.jpx.co.jp/disc/{code}/1401{row.number}.pdf"
        item = dict(id=f"disclosure:{row.number}", published_at=row.published_at,
                    document_type=row.document_type, period_end=row.period_end,
                    source="J-Quants /fins/summary", original_url=url)
        try:
            data = fetch(url)
            if not data.startswith(b"%PDF-"):
                raise ValueError("Expected an original PDF")
            try:
                value = PdfReader(BytesIO(data)).pages[0].extract_text()
            except DependencyError:
                with pdfium.PdfDocument(data) as document:
                    page = document[0]
                    value = page.get_textpage().get_text_bounded()
                    page.close()
            excerpt = value.strip()[:3500]
            if not excerpt:
                raise ValueError("No text on page 1")
            item.update(sha256=sha256(data).hexdigest(), page=1, excerpt=excerpt)
        except (OSError, ValueError, IndexError, PyPdfError, pdfium.PdfiumError) as err:
            missing.append(f"{row.number} original PDF: {err}")
        if "FinancialStatements" in row.document_type:
            xbrl = f"https://www2.jpx.co.jp/disc/{code}/0812{row.number}.zip"
            try:
                facts = read_summary(xbrl, fetch)
                if facts:
                    item.update(xbrl_url=xbrl, financial_facts=facts)
                else:
                    missing.append(f"{row.number} 対応する連結XBRL指標なし")
            except (OSError, ValueError) as err:
                missing.append(f"{row.number} XBRL: {err}")
        items.append(item)
    return items, missing


def boj_news(cutoff, fetch):
    start = cutoff - timedelta(days=30)
    items, missing = [], []
    for year in range(start.year, cutoff.year+1):
        archive = f"https://www.boj.or.jp/mopo/mpmdeci/state_{year}/index.htm"
        try:
            soup = BeautifulSoup(fetch(archive), "html.parser", from_encoding="utf-8")
        except (OSError, ValueError) as err:
            missing.append(f"{archive}: {err}")
            continue
        rows_seen = 0
        for row in soup.select("tr"):
            link = row.select_one("td a[href]")
            if not link:
                continue
            match = re.search(r"(\d{4})年\s*(\d+)月\s*(\d+)日", row.get_text(" ", strip=True))
            if not match:
                continue
            rows_seen += 1
            day = date(*map(int, match.groups()))
            if not start.date() <= day <= cutoff.date():
                continue
            title = link.get_text(strip=True)
            if "当面の金融政策運営について" not in title:
                continue
            url = urljoin(archive, link["href"])
            try:
                data = fetch(url)
                page = BeautifulSoup(data, "html.parser", from_encoding="utf-8")
                label = page.find("dt", string=re.compile("公表日時"))
                times = label.find_next_sibling("dd") if label else None
                stamp = next((li.get_text(strip=True) for li in times.select("li")
                              if li.get_text(strip=True).startswith(title)), "") if times else ""
                m = re.search(r"(\d+)月(\d+)日\([^)]*\)\s*(\d+):(\d+)", normalize("NFKC", stamp))
                if not m:
                    raise ValueError("Release time unavailable")
                month, dom, hour, minute = map(int, m.groups())
                published = datetime(year, month, dom, hour, minute, tzinfo=JAPAN.timezone)
                if published.date() != day:
                    raise ValueError("Conflicting publication dates")
                if not start < published <= cutoff:
                    continue
                marker = page.find(string=lambda s: isinstance(s, Comment) and "[START] CONTENT_2" in s)
                paragraphs = []
                if marker:
                    for p in marker.find_all_next("p"):
                        value = p.get_text(" ", strip=True)
                        if value in ("以上", "（参考）"):
                            break
                        paragraphs.append(value)
                    else:
                        raise ValueError("End of decision text unavailable")
                if not paragraphs:
                    raise ValueError("Decision text unavailable")
                items.append(dict(id=f"boj:{day}:policy", published_at=published, source=url,
                                  title=title, excerpt="\n".join(paragraphs),
                                  sha256=sha256(data).hexdigest()))
            except (OSError, ValueError) as err:
                missing.append(f"BOJ archive entry {day}: {err}")
        if not rows_seen:
            missing.append(f"No dated entries recognized in {archive}")
    return items, missing


def collect(source, code, cutoff, fetch=download, *, fred_key=None, policy_query=None,
            materials=None, previous=None, benchmarks=()):
    if cutoff.utcoffset() is None:
        raise ValueError("Timezone required")
    cutoff = cutoff.astimezone(JAPAN.timezone)
    archive_fetch = fetch
    if fetch is download:
        opener = build_opener(HTTPCookieProcessor(CookieJar()))
        archive_fetch = partial(download, open_request=opener.open)
    report = dict(code=code, as_of=cutoff, status="ok", sources={},
                  coverage_limits=["市場コンセンサス未取得", "共通政策は日銀、業種別政策は米国官報の検索語に一致した公表資料",
                                   "TDnetは判断当日の公開一覧。企業発表アーカイブは8306のみ",
                                   "追加PDFの抜粋は各取得元5件・各5ページまで",
                                   "独立した報道・業界ニュースは未取得"])
    supplemental_result = select_materials(materials, code, cutoff) if materials is not None else ([], [])
    if previous is not None:
        report["supplemental_changes"] = changes(previous, supplemental_result[0], code, cutoff)
    readers = [
        ("prices", lambda: prices(source, code, cutoff)),
        ("disclosures", lambda: disclosures(source, code, cutoff, fetch)),
        ("fundamentals", lambda: fundamentals(
            source, code, cutoff, next(iter(report["sources"]["prices"]["items"]), None))),
        ("supply_demand", lambda: supply_demand(
            source, code, cutoff, next(iter(report["sources"]["prices"]["items"]), None))),
        ("us_markets", lambda: overseas(cutoff, fetch)),
        ("social_news", lambda: boj_news(cutoff, fetch)),
        ("timely_disclosures", lambda: with_excerpts(tdnet(cutoff, fetch, code), fetch, cutoff)),
        ("industry_policy", lambda: policy_news(cutoff, policy_query or DEFAULT_QUERIES.get(code), fetch)),
        ("macro", lambda: macro_observations(cutoff, fred_key, fetch)),
        ("company_archive", lambda: listed_company_archive(code, cutoff, archive_fetch)),
        ("issuer_news", lambda: with_excerpts(mufg_releases(cutoff, fetch), fetch, cutoff)
         if code == "83060" else ([], ["企業公式ニュースのアーカイブ未登録"])),

    ]
    if benchmarks:
        readers.append(("benchmarks", lambda: benchmark_prices(
            source, benchmarks, cutoff, next(iter(report["sources"]["prices"]["items"]), None))))
    if materials is not None:
        readers.append(("supplemental_materials", lambda: supplemental_result))
    for key, read in readers:
        try:
            if key in ("prices", "disclosures", "fundamentals", "supply_demand") and source is None:
                raise MarketDataError("JQUANTS_API_KEY is missing")
            items, missing = read()
            status = "partial" if missing else "ok" if items else "no_match"
        except (MarketDataError, OSError, ValueError, KeyError, TypeError) as err:
            items, missing, status = [], [str(err)], "error"
        report["sources"][key] = dict(status=status, retrieved_at=datetime.now(JAPAN.timezone),
                                      items=items, missing=missing)
        if missing:
            report["status"] = "partial"
    report["sources"]["social_news"]["from_exclusive"] = cutoff - timedelta(days=30)
    return report
