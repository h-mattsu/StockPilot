"""TOPIX-linked ETF (1306) as the benchmark that can actually be bought, with its yearly distribution.

The distribution history (``docs/benchmark/13060-distributions.json``) is per unit after the 2026-04-01 1:10 split,
the same basis as J-Quants adjusted prices. A holder is paid when the ETF is held at the close before the ex-date:
bought at an open strictly before the ex-date, and sold at or after the ex-date's open. Distributions are added as
cash (not reinvested) and before tax, like the stock dividends they are compared with.
"""

from datetime import date
from decimal import Decimal
import json
from pathlib import Path

from .valuation import estimated_ex_date, ex_date_from_sessions

CODE = "13060"
DEFAULT = Path(__file__).resolve().parents[1] / "docs" / "benchmark" / "13060-distributions.json"


def load_distributions(path=DEFAULT):
    saved = json.loads(Path(path).read_text(encoding="utf-8"))
    return [(date.fromisoformat(r["record_date"]), Decimal(r["amount_yen"])) for r in saved["distributions"]]


def ex_dates(distributions, sessions=None):
    """``{ex_date: yen per unit}``. The calendar gives the ex-date; without one, a weekday estimate."""
    out = {}
    for record, amount in distributions:
        ex = ex_date_from_sessions(record, sessions) if sessions else None
        out[ex or estimated_ex_date(record)] = amount
    return out


def paid_between(events, bought_on, sold_on):
    """Yen per unit paid to a holder bought at ``bought_on``'s open and sold on ``sold_on`` (open or close)."""
    return sum((amount for ex, amount in events.items() if bought_on < ex <= sold_on), Decimal(0))


def total_ratio(events, bought_on, entry, sold_on, exit_):
    """(exit price + distributions) / entry price, all per unit on the adjusted basis."""
    return (float(exit_) + float(paid_between(events, bought_on, sold_on))) / float(entry)
