"""Before a purchase: what it costs, the cash left, how much of the account one stock becomes, and the loss in yen.

Only arithmetic on what the user enters (shares, the price expected, the cash in the account) and on the holdings
valued at the newest daily check's close; it never trades. The loss can be larger than the stop,
especially with exits at the next open: in plan-test-v1 (2017–2022, +10%/−8%/20 sessions) the trades sold at the
stop lost −10.0% on average and the worst trade lost −32.6%. The losses below are therefore shown at the stop and at
gaps of −10%, −20% and −33%, and for every stock held falling −10% on the same day.
"""

import json
from pathlib import Path
from .names import label as named

GAPS = (-10, -20, -33)
COMMON_DROP = -10
GAP_NOTE = ("損切りは引けで判定し翌営業日の寄付きで売るため、損失は損切りの幅より大きくなりうる。過去検証（plan-test-v1、"
            "2017〜2022年）では損切りで売った取引の平均が −10.0%、最悪の取引が −32.6%。手数料・スプレッドは含めない")
CONCENTRATION_PCT = 30  # one stock above this share of the account is pointed out (not a validated limit)


def latest_values(reports_dir, open_positions):
    """Each open purchase with its value at the newest check's close, or the fill for one bought after that check.

    A purchase with neither keeps ``value_yen=None``: it still counts in the number of stocks and shares.
    """
    paths = sorted(Path(reports_dir).glob("????-??-??.json"))
    rows, day = {}, None
    if paths:
        saved = json.loads(paths[-1].read_text(encoding="utf-8"))
        day = saved["date"]
        rows = {(r["code"], r["bought_on"]): r for r in saved["positions"]}
    held, missing = [], []
    for p in open_positions:
        row = rows.get((p.code, str(p.bought_on)))
        if row and row.get("value_yen") is not None and row["shares"] == p.shares:
            value = float(row["value_yen"])
        elif p.price is not None:
            value = float(p.price * p.shares)
            missing.append(f"{p.name or p.code}（{p.bought_on} 買付）は確認の終値がないため約定額で計算")
        else:
            value = None
            missing.append(f"{p.name or p.code}（{p.bought_on} 買付）は評価額がない。株数・銘柄数には数え、金額からは外す")
        held.append(dict(code=p.code, name=p.name, shares=p.shares, value_yen=value))
    return held, day, missing


def check(code, name, shares, price, cash, held, stop_pct, rules, entry_status=None, max_loss_yen=None,
          stop_order=False):
    """The numbers for buying ``shares`` of ``code`` at ``price`` with ``cash`` in the account.

    ``held`` are the open purchases with ``value_yen`` (None when unknown). Counts of stocks and shares use every
    purchase; amounts use those with a value, and ``partial`` says when some were left out.
    ``rules`` are the watchlist's ``max_names``, ``max_shares`` and, when set, ``max_yen`` (per stock) and
    ``min_cash_pct`` (cash to keep). ``entry_status`` is the stock's watchlist status
    (None when it is not on the watchlist).
    """
    if shares <= 0 or price <= 0 or cash < 0:
        raise ValueError("株数・価格は正の数、現金は 0 以上にしてください")
    cost = float(shares * price)
    known = [h for h in held if h["value_yen"] is not None]
    unknown = sorted({h["name"] or h["code"] for h in held if h["value_yen"] is None})
    stocks = sum(h["value_yen"] for h in known)
    account = float(cash) + stocks
    names = {h["code"]: h["name"] for h in held}
    names[code] = name or names.get(code)
    by_name = {}
    for h in known:
        by_name[h["code"]] = by_name.get(h["code"], 0.0) + h["value_yen"]
    by_name[code] = by_name.get(code, 0.0) + cost
    share = lambda v: round(100 * v / account, 1) if account else None
    loss = lambda pct: dict(pct=pct, yen=round(cost * pct / 100), of_account_pct=share(cost * pct / 100))
    stocks_after = stocks + cost
    weights = sorted(((c, names[c] or c, round(v), share(v)) for c, v in by_name.items()), key=lambda x: -x[2])
    top = weights[0]
    out = dict(code=code, name=name, shares=shares, price=float(price), cost_yen=round(cost), cash_yen=float(cash),
               cash_after_yen=round(float(cash) - cost), account_yen=round(account), partial=unknown,
               stocks_after_pct=share(stocks_after), this_stock_pct=share(by_name[code]),
               largest=dict(code=top[0], name=top[1], yen=top[2], pct=top[3]),
               names_after=len(names), shares_after=shares + sum(h["shares"] for h in held if h["code"] == code),
               losses=[loss(stop_pct), *[loss(g) for g in GAPS if g < stop_pct]],
               common_drop=dict(pct=COMMON_DROP, yen=round(stocks_after * COMMON_DROP / 100),
                                of_account_pct=share(stocks_after * COMMON_DROP / 100)),
               watchlist_status=entry_status, note=GAP_NOTE)
    if stop_order:
        from .watch_page import plan_prices

        stop = plan_prices(float(price), dict(stop_pct=stop_pct))[1]
        result = (stop - float(price)) * shares
        out["losses"][0] = dict(pct=100 * result / cost, yen=round(result), of_account_pct=share(result), stop=stop)
        out["note"] = "逆指値は注文案と同じ呼値に切り下げた。急落や翌朝の値飛びで、実際の損失は概算を超えることがある。手数料・スプレッドは含めない"
    warnings = []
    if out["cash_after_yen"] < 0:
        warnings.append(f"現金が {-out['cash_after_yen']:,}円 足りない")
    if rules.get("max_names") is not None and len(names) > rules["max_names"]:
        warnings.append(f"買うと {len(names)}銘柄になり、上限 {rules['max_names']}銘柄を超える")
    this_yen = round(by_name[code])
    if rules.get("max_yen") and this_yen > rules["max_yen"]:
        warnings.append(f"買った後、この銘柄が {this_yen:,}円になり、1銘柄の上限 {round(rules['max_yen']):,}円を超える")
    cash_pct = share(max(out["cash_after_yen"], 0))
    if rules.get("min_cash_pct") and cash_pct is not None and cash_pct < rules["min_cash_pct"]:
        warnings.append(f"買った後の現金が口座の {cash_pct}% で、残すと決めた {rules['min_cash_pct']}% を下回る")
    if max_loss_yen is not None and abs(out["losses"][0]["yen"]) > max_loss_yen:
        warnings.append(f"損切り時の概算損失が銘柄別の許容損失額 {max_loss_yen:,}円を超える")
    if rules.get("max_shares") and out["shares_after"] > rules["max_shares"]:
        warnings.append(f"この銘柄が {out['shares_after']}株になり、上限 {rules['max_shares']}株を超える")
    for c, label, value, pct in weights:
        if pct is not None and pct > CONCENTRATION_PCT:
            what = "買った後、この銘柄が" if c == code else f"保有中の{label}（{c[:4]}）が"
            warnings.append(f"{what}口座の {pct}%（{value:,}円）"
                            f"（{CONCENTRATION_PCT}% を超える。検証した上限ではない）")
    if unknown:
        warnings.append(f"評価額のない保有（{'・'.join(unknown)}）があり、金額と比率は判明分だけで計算している")
    if entry_status is None:
        warnings.append("監視リストにない銘柄。新しく買うのは監視リストの銘柄で、買う条件を満たしたときだけにする")
    elif entry_status != "buy" and entry_status != "held":
        warnings.append(f"監視リストの状態が「終値の条件を満たした」ではない（{entry_status}）")
    out["warnings"] = warnings
    return out


def lines(result, valued_on, missing):
    who = named(result["name"], result["code"])
    out = [f"# 買う前の確認：{who} {result['shares']}株 × {result['price']:,.0f}円", ""]
    if result["warnings"]:
        out += ["## 注意", *[f"- {w}" for w in result["warnings"]], ""]
    part = "（判明分のみ）" if result["partial"] else ""
    top = result["largest"]
    out += [f"- 買う額 {result['cost_yen']:,}円。残る現金 {result['cash_after_yen']:,}円",
            f"- 口座（現金＋保有の時価{f'、{valued_on} の終値' if valued_on else ''}）{result['account_yen']:,}円{part}のうち、"
            f"買った後の株は {result['stocks_after_pct']}%、この銘柄は {result['this_stock_pct']}%（{result['shares_after']}株）",
            f"- 買った後は {result['names_after']}銘柄。いちばん大きいのは {named(top['name'], top['code'])}"
            f"{top['yen']:,}円で、口座の {top['pct']}%", "",
            "## この買いで出うる損失"]
    for i, loss in enumerate(result["losses"]):
        label = "損切りの条件どおりに売れた場合" if i == 0 else "翌朝に急落して寄付きで売った場合"
        if "stop" in loss:
            label = f"逆指値 {loss['stop']:,}円で売れた場合"
        out.append(f"- {loss['pct']:g}%：{loss['yen']:,}円（口座の {loss['of_account_pct']}%）… {label}")
    drop = result["common_drop"]
    out += [f"- 保有する株がすべて同じ日に {drop['pct']}%：{drop['yen']:,}円{part}（口座の {drop['of_account_pct']}%）",
            "", f"注：{result['note']}"]
    if missing:
        out += ["", *[f"- {m}" for m in missing]]
    return out
