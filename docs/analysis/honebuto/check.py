"""Did the 33 sectors named most in the government's Basic Policy (骨太の方針) beat the other sectors afterwards?

Exploratory; the protocol (protocol.md) and KEYWORDS were fixed before any return was computed.

    python check.py TEXT_DIR            # 2017-2021: counts, picks and returns -> result.json
    python check.py TEXT_DIR --holdout  # also 2022-2025 (kept for a later check; do not run before that)

TEXT_DIR holds <year>.txt extracted from the Cabinet Office PDFs with pypdf (see protocol.md).
"""
import gzip
import json
import os
import sys
import unicodedata
from datetime import date
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = Path(os.environ.get("STOCKPILOT_ROOT", HERE.parents[2]))
sys.path.insert(0, str(HERE.parents[2]))
from stockpilot import swing_data  # noqa: E402
from stockpilot.valuation import add_months  # noqa: E402

DECIDED = {
    2016: date(2016, 6, 2), 2017: date(2017, 6, 9), 2018: date(2018, 6, 15), 2019: date(2019, 6, 21),
    2020: date(2020, 7, 17), 2021: date(2021, 6, 18),
}
YEARS = (2017, 2018, 2019, 2020, 2021)
HOLDOUT = (2022, 2023, 2024, 2025)  # dates to be read from the PDFs when the hold-out is run
TOP = 5
MONTHS = (6, 12)
MIN_YEN = 1e8
BENCH = "13060"

SECTOR_NAMES = {
    "0050": "水産・農林", "1050": "鉱業", "2050": "建設", "3050": "食料品", "3100": "繊維", "3150": "パルプ・紙",
    "3200": "化学", "3250": "医薬品", "3300": "石油・石炭", "3350": "ゴム", "3400": "ガラス・土石", "3450": "鉄鋼",
    "3500": "非鉄金属", "3550": "金属製品", "3600": "機械", "3650": "電気機器", "3700": "輸送用機器", "3750": "精密機器",
    "3800": "その他製品", "4050": "電気・ガス", "5050": "陸運", "5100": "海運", "5150": "空運", "5200": "倉庫・運輸",
    "5250": "情報・通信", "6050": "卸売", "6100": "小売", "7050": "銀行", "7100": "証券", "7150": "保険",
    "7200": "その他金融", "8050": "不動産", "9050": "サービス",
}

# Words that mean a tailwind for the sector (fixed before returns were computed; words for headwinds left out).
KEYWORDS = {
    "0050": ["農林水産", "農業", "林業", "水産業", "漁業", "スマート農業"],
    "1050": ["資源開発"],
    "2050": ["国土強靱化", "防災", "減災", "老朽化", "公共投資", "社会資本", "耐震", "住宅"],
    "3050": ["食品", "食料"],
    "3200": ["素材"],
    "3250": ["創薬", "医薬品産業", "新薬", "ワクチン", "治療薬", "バイオ"],
    "3450": ["鉄鋼"],
    "3500": ["レアメタル", "非鉄"],
    "3600": ["ロボット", "省力化", "工作機械", "建設機械", "防衛"],
    "3650": ["半導体", "蓄電池", "電子部品", "センサー"],
    "3700": ["自動運転", "電動車", "電気自動車", "次世代自動車", "自動車", "造船"],
    "3750": ["医療機器"],
    "4050": ["再生可能エネルギー", "原子力", "洋上風力", "水素", "電力"],
    "5050": ["物流", "鉄道", "公共交通"],
    "5100": ["海運"],
    "5150": ["観光", "訪日", "インバウンド", "航空"],
    "5200": ["物流", "港湾"],
    "5250": ["デジタル", "AI", "人工知能", "5G", "ビッグデータ", "クラウド", "サイバー", "ソフトウェア", "通信", "IoT"],
    "6100": ["消費喚起", "商店街"],
    "7050": ["地域金融", "地域銀行", "地方銀行"],
    "7100": ["貯蓄から投資", "資産形成"],
    "7200": ["キャッシュレス", "フィンテック", "FinTech"],
    "8050": ["不動産", "都市再生", "空き家", "まちづくり"],
    "9050": ["観光", "訪日", "インバウンド", "介護", "保育", "人材派遣", "外国人材"],
}


def normalize(text):
    return "".join(unicodedata.normalize("NFKC", text).split())


def scores(text):
    """Keyword hits per sector per 10,000 characters of the normalized text."""
    body = normalize(text)
    return {s: round(sum(body.count(w) for w in words) * 1e4 / len(body), 3) for s, words in KEYWORDS.items()}


def picks(now, before):
    level = sorted(now, key=lambda s: (-now[s], s))
    level = [s for s in level if now[s] > 0][:TOP]
    rise = {s: round(now[s] - before.get(s, 0), 3) for s in now}
    risen = [s for s in sorted(rise, key=lambda s: (-rise[s], s)) if rise[s] > 0][:TOP]
    return level, risen, rise


def sectors(day):
    path = ROOT / "data" / "supply" / "sector33" / f"{day:%Y-%m}.json.gz"
    return json.loads(gzip.open(path).read())


def pct(a, b):
    return round((a / b - 1) * 100, 2)


def returns(years):
    """{year: {"entry": day, months: {"exit": day, "sectors": {s33: (pct, n)}, "bench": pct}}}"""
    first = min(DECIDED[y] for y in years)
    sessions, bars, masters, _ = swing_data.load(ROOT / "data" / "swing", first=first)
    plan = {}
    for y in years:
        entry = min(d for d in sessions if d > DECIDED[y])
        exits = {m: max(d for d in sessions if d <= add_months(entry, m)) for m in MONTHS}
        plan[y] = (entry, exits)
    last_needed = max(e for _, ex in plan.values() for e in ex.values())
    wanted = {DECIDED[y] for y in years} | {e for e, _ in plan.values()}
    snap, last_close = {}, {}
    exit_days = {e: [] for _, ex in plan.values() for e in ex.values()}
    for d, rows in bars():
        if d > last_needed:
            break
        for c, b in rows.items():
            if b[3]:
                last_close[c] = b[3]
        if d in wanted:
            snap[d] = rows
        if d in exit_days:
            snap[("close", d)] = dict(last_close)
    out = {}
    for y in years:
        entry, exits = plan[y]
        day = DECIDED[y]
        s33, market = sectors(day), masters.get(f"{day:%Y-%m}", {})
        names = [c for c, b in snap[day].items()
                 if c in market and s33.get(c) not in (None, "9999") and (b[5] or 0) >= MIN_YEN
                 and c in snap[entry] and snap[entry][c][0]]
        res = {"decided": str(day), "entry": str(entry), "universe": len(names)}
        for m, ex in exits.items():
            closes = snap[("close", ex)]
            by = {}
            for c in names:
                if c in closes:
                    by.setdefault(s33[c], []).append(pct(closes[c], snap[entry][c][0]))
            bench = pct(closes[BENCH], snap[entry][BENCH][0]) if BENCH in closes and BENCH in snap[entry] else None
            res[m] = {"exit": str(ex), "bench_pct": bench,
                      "sectors": {s: [round(sum(v) / len(v), 2), len(v)] for s, v in sorted(by.items())}}
        out[y] = res
    return out


def main(text_dir, holdout=False):
    years = YEARS + (HOLDOUT if holdout else ())
    if holdout:
        raise SystemExit("2022-2025 は後で確かめる分。日付を PDF で確かめて DECIDED に足してから実行する")
    texts = {y: (Path(text_dir) / f"{y}.txt").read_text() for y in (min(years) - 1,) + years}
    sc = {y: scores(t) for y, t in texts.items()}
    chosen = {}
    for y in years:
        level, risen, rise = picks(sc[y], sc[y - 1])
        chosen[y] = {"level": level, "rise": risen, "rise_by": rise}
    ret = returns(years)
    table = {}
    for y in years:
        row = {}
        for m in MONTHS:
            secs = ret[y][m]["sectors"]
            allavg = round(sum(v[0] for v in secs.values()) / len(secs), 2)
            row[m] = {"all_sectors_pct": allavg, "bench_pct": ret[y][m]["bench_pct"]}
            for how in ("level", "rise"):
                got = [secs[s][0] for s in chosen[y][how] if s in secs]
                avg = round(sum(got) / len(got), 2) if got else None
                row[m][how] = {"pct": avg, "excess_pt": None if avg is None else round(avg - allavg, 2)}
        table[y] = row
    verdict = {}
    for m in MONTHS:
        for how in ("level", "rise"):
            ex = [table[y][m][how]["excess_pt"] for y in years if table[y][m][how]["excess_pt"] is not None]
            mean = round(sum(ex) / len(ex), 2)
            wins = sum(e > 0 for e in ex)
            verdict[f"{how}_{m}m"] = {"years_positive": wins, "years": len(ex), "mean_excess_pt": mean,
                                      "promising": m == 12 and wins >= 4 and mean >= 3}
    result = {"protocol": "protocol.md", "exploratory": True, "years": list(years), "top": TOP,
              "scores": {y: sc[y] for y in sorted(sc)}, "chosen": chosen, "returns": ret, "table": table,
              "verdict": verdict, "sector_names": SECTOR_NAMES}
    (HERE / "result.json").write_text(json.dumps(result, ensure_ascii=False, indent=1, default=str) + "\n")
    for y in years:
        print(y, "量:", [SECTOR_NAMES[s] for s in chosen[y]["level"]], "増え方:", [SECTOR_NAMES[s] for s in chosen[y]["rise"]])
        for m in MONTHS:
            r = table[y][m]
            print(f"  {m}か月 全業種 {r['all_sectors_pct']:+.1f}% 1306 {r['bench_pct']:+.1f}% "
                  f"量 {r['level']['pct']:+.1f}%（超過 {r['level']['excess_pt']:+.1f}） "
                  f"増え方 {r['rise']['pct']:+.1f}%（超過 {r['rise']['excess_pt']:+.1f}）")
    print(json.dumps(verdict, ensure_ascii=False))


if __name__ == "__main__":
    main(sys.argv[1], holdout="--holdout" in sys.argv[2:])
