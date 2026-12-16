"""J-Quants API V2 adapter."""

import json
import re
from collections.abc import Iterator
from datetime import date, datetime, time
from decimal import Decimal, InvalidOperation
from time import monotonic, sleep
from urllib.error import HTTPError
from urllib.parse import urlencode
from urllib.request import Request, urlopen

from .fundamentals import Disclosure, Forecast, ProfitForecast
from .market import JAPAN, DailyBar, Issue, MarketDataError, PriceSnapshot, Valuation

BASE_URL = "https://api.jquants.com/v2"
DIVIDEND_PERIODS = ("1Q", "2Q", "3Q", "FY")


def issue_code(value: str) -> str:
    code = value.upper()
    if not re.fullmatch(r"[0-9A-Z]{4,5}", code):
        raise ValueError("Expected a four- or five-character issue code")
    return f"{code}0" if len(code) == 4 else code


def read_number(value: object) -> Decimal | None:
    if value is None:
        return None
    if not isinstance(value, (int, Decimal)) or isinstance(value, bool):
        raise ValueError("Expected a number")
    number = Decimal(value)
    if not number.is_finite():
        raise ValueError("Expected a finite number")
    return number


class JQuantsMarketData:
    def __init__(self, api_key: str, *, retry_rate_limits: bool = False):
        self.api_key = api_key
        self.retry_rate_limits = retry_rate_limits

    def _rows(
        self, path: str, params: dict[str, str], *, deadline: float | None = None
    ) -> Iterator[dict]:
        seen_keys = set()
        retried = False
        while True:
            timeout = 20 if deadline is None else min(20, deadline - monotonic())
            if timeout <= 0:
                raise TimeoutError("J-Quants time budget expired")
            request = Request(
                f"{BASE_URL}{path}?{urlencode(params)}",
                headers={"x-api-key": self.api_key},
            )
            try:
                with urlopen(request, timeout=timeout) as response:
                    payload = json.load(response, parse_float=Decimal, parse_constant=Decimal)
            except HTTPError as error:
                error.close()
                if error.code == 429 and self.retry_rate_limits and not retried:
                    if deadline is None or deadline - monotonic() > 65:
                        sleep(62)
                        retried = True
                        continue
                raise MarketDataError(f"J-Quants {path} returned HTTP {error.code}") from None
            except (OSError, ValueError) as error:
                if deadline is not None and (
                    isinstance(error, TimeoutError)
                    or isinstance(getattr(error, "reason", None), TimeoutError)
                ) and monotonic() >= deadline:
                    raise TimeoutError("J-Quants time budget expired") from error
                raise MarketDataError(f"Could not read J-Quants data at {path}") from error

            if not isinstance(payload, dict) or not isinstance(payload.get("data"), list):
                raise MarketDataError(f"Unexpected J-Quants response at {path}")
            retried = False
            for row in payload["data"]:
                if not isinstance(row, dict):
                    raise MarketDataError(f"Invalid J-Quants record at {path}")
                yield row

            key = payload.get("pagination_key")
            if key is None or key == "":
                return
            if not isinstance(key, str) or key in seen_keys:
                raise MarketDataError(f"Invalid J-Quants pagination key at {path}")
            seen_keys.add(key)
            params = {**params, "pagination_key": key}

    def records(self, path: str, params: dict[str, str]) -> Iterator[dict]:
        """Raw rows of an endpoint that has no typed reader."""
        return self._rows(path, params)

    def calendar(
        self, start: date, end: date, *, timeout: float | None = None
    ) -> dict[date, bool]:
        calendar = {}
        deadline = None if timeout is None else monotonic() + timeout
        params = {"from": str(start), "to": str(end)}
        for row in self._rows("/markets/calendar", params, deadline=deadline):
            try:
                day = date.fromisoformat(row["Date"])
                division = row["HolDiv"]
                if division not in ("0", "1", "2", "3") or day in calendar:
                    raise ValueError("Invalid calendar entry")
                calendar[day] = division in ("1", "2")
            except (KeyError, TypeError, ValueError) as error:
                raise MarketDataError("Invalid J-Quants calendar record") from error
        return calendar

    def issues(self, trade_date: date) -> dict[str, Issue]:
        issues = {}
        for row in self._rows("/equities/master", {"date": str(trade_date)}):
            code = self._read_code(row, trade_date, issues)
            try:
                name, market, product = row["CoName"], row["Mkt"], row["ProdCat"]
                if not all(isinstance(field, str) and field for field in (name, market, product)):
                    raise ValueError("Invalid issue master fields")
            except (KeyError, ValueError) as error:
                raise MarketDataError("Invalid J-Quants issue master record") from error
            common = product == "011" and code.endswith("0")
            issues[code] = Issue(name, common and market == "0111", row.get("S33") or None, market, common)
        return issues

    def daily_bars(self, trade_date: date) -> dict[str, DailyBar]:
        bars = {}
        for row in self._rows("/equities/bars/daily", {"date": str(trade_date)}):
            code = self._read_code(row, trade_date, bars)
            bars[code] = self._read_bar(row)
        return bars

    def price_snapshot(self, trade_date: date) -> dict[str, PriceSnapshot]:
        """All issues' unadjusted close, split-adjusted close and turnover on one session."""
        snapshot = {}
        for row in self._rows("/equities/bars/daily", {"date": str(trade_date)}):
            code = self._read_code(row, trade_date, snapshot)
            try:
                snapshot[code] = PriceSnapshot(read_number(row["C"]), read_number(row["AdjC"]),
                                               read_number(row["Va"]), read_number(row.get("AdjO")),
                                               read_number(row.get("AdjH")), read_number(row.get("AdjL")))
            except (KeyError, InvalidOperation, ValueError) as error:
                raise MarketDataError("Invalid J-Quants daily price record") from error
        return snapshot

    def valuations(self, trade_date: date) -> dict[str, Valuation]:
        """All issues' daily valuation (company-forecast EPS, PER, PBR, ROE, market cap in million yen)."""
        values = {}
        for row in self._rows("/equities/valuation", {"date": str(trade_date)}):
            code = self._read_code(row, trade_date, values)
            try:
                values[code] = Valuation(*(self._financial_number(row, field) for field in
                                           ("EPS", "FwdEPS", "PER", "FwdPER", "PBR", "ROE", "FwdROE",
                                            "MktCap")))
            except (InvalidOperation, ValueError, TypeError) as error:
                raise MarketDataError("Invalid J-Quants valuation record") from error
        return values

    def profit_forecasts(self, disclosed_on: date) -> list[ProfitForecast]:
        """Every company profit forecast in the financial summaries disclosed on ``disclosed_on``.

        A summary carries the current fiscal year's forecast and, in full-year results, the next year's.
        """
        found = []
        for row in self._rows("/fins/summary", {"date": str(disclosed_on)}):
            found += self.forecasts_from_row(row, disclosed_on)
        return found

    @classmethod
    def forecasts_from_row(cls, row: dict, disclosed_on: date) -> list[ProfitForecast]:
        """The current and next fiscal year's profit forecasts in one summary row (also used on cached rows)."""
        found = []
        try:
            code = row["Code"]
            if row["DiscDate"] != str(disclosed_on) or not isinstance(code, str) or len(code) != 5:
                raise ValueError("Unexpected disclosure date or code")
            order = (row["DiscDate"], row.get("DiscTime") or "", row.get("DiscNo") or "")
            for prefix, end, net in (("", "CurFYEn", "FNP"), ("Nx", "NxtFYEn", "NxFNp")):
                if not row.get(end):
                    continue
                values = [cls._financial_number(row, field) for field in (prefix + "FOdP", prefix + "FOP", net)]
                if all(v is None for v in values):
                    continue
                found.append(ProfitForecast(code, disclosed_on, order, date.fromisoformat(row[end]), *values))
        except (KeyError, TypeError, InvalidOperation, ValueError) as error:
            raise MarketDataError("Invalid J-Quants financial summary record") from error
        return found

    def history(
        self, code: str, start: date, end: date, *, timeout: float
    ) -> dict[date, DailyBar]:
        bars = {}
        params = {"code": code, "from": str(start), "to": str(end)}
        for row in self._rows("/equities/bars/daily", params, deadline=monotonic() + timeout):
            try:
                day = date.fromisoformat(row["Date"])
            except (KeyError, TypeError, ValueError) as error:
                raise MarketDataError("Invalid J-Quants daily price date") from error
            if row.get("Code") != code or not start <= day <= end or day in bars:
                raise MarketDataError("J-Quants returned an unexpected history record")
            bars[day] = self._read_bar(row)
        return bars

    @staticmethod
    def _read_bar(row: dict) -> DailyBar:
        try:
            return DailyBar(
                read_number(row["C"]), read_number(row["Va"]), read_number(row["AdjFactor"]),
                read_number(row.get("Vo")), row.get("ExRT") != "3",
            )
        except (KeyError, InvalidOperation, ValueError) as error:
            raise MarketDataError("Invalid J-Quants daily price record") from error

    def disclosures(self, code: str) -> list[Disclosure]:
        disclosures = []
        for row in self._rows("/fins/summary", {"code": code}):
            if row.get("Code") != code:
                raise MarketDataError("Invalid J-Quants financial summary record")
            disclosures.append(self.parse_summary(row))
        return disclosures

    @classmethod
    def parse_summary(cls, row: dict) -> Disclosure:
        """One ``/fins/summary`` row as a ``Disclosure`` (also used on cached rows)."""
        self = cls
        try:
            published_at = datetime.combine(
                date.fromisoformat(row["DiscDate"]), time.fromisoformat(row["DiscTime"]),
                JAPAN.timezone,
            )
            kind = row["DocType"]
            base_scope = "nonconsolidated" if "_NonConsolidated_" in kind else "consolidated"
            forecasts = []
            for prefix, start, end in (("", "CurFYSt", "CurFYEn"), ("Nx", "NxtFYSt", "NxtFYEn")):
                if not row.get(start) or not row.get(end):
                    continue
                fields = (("sales", "FSales", "FNCSales"), ("operating_profit", "FOP", "FNCOP"),
                          ("net_income", "FNp" if prefix else "FNP", "FNCNP"),
                          ("eps", "FEPS", "FNCEPS"),
                          *((f"dividend_{label.lower()}", f"FDiv{label}", None)
                            for label in (*DIVIDEND_PERIODS, "Ann")))
                for metric, standard, individual in fields:
                    # Dividends are declared by the issuer, not per consolidation scope.
                    scopes = ((standard, "company" if metric.startswith("dividend_") else base_scope),
                              (individual, "nonconsolidated"))
                    for field, scope in scopes:
                        if field is None:
                            continue
                        amount = self._financial_number(row, prefix + field)
                        if amount is not None:
                            forecasts.append(Forecast(date.fromisoformat(row[start]),
                                                      date.fromisoformat(row[end]), scope,
                                                      metric, amount))
            return Disclosure(
                row["DiscNo"], published_at, kind,
                date.fromisoformat(row["CurPerSt"]) if row.get("CurPerSt") else None,
                date.fromisoformat(row["CurPerEn"]) if row.get("CurPerEn") else None,
                self._financial_number(row, "Sales"),
                self._financial_number(row, "OP"), self._financial_number(row, "NP"),
                tuple(forecasts),
                row.get("CurPerType") or None,
                date.fromisoformat(row["CurFYSt"]) if row.get("CurFYSt") else None,
                date.fromisoformat(row["CurFYEn"]) if row.get("CurFYEn") else None,
                *(self._financial_number(row, field)
                  for field in ("EPS", "BPS", "ShEq", "TA", "EqAR", "ShOutFY", "TrShFY")),
                tuple((label, amount) for label in DIVIDEND_PERIODS
                      if (amount := self._financial_number(row, f"Div{label}")) is not None),
            )
        except (KeyError, TypeError, InvalidOperation, ValueError) as error:
            raise MarketDataError("Invalid J-Quants financial summary record") from error

    @staticmethod
    def _financial_number(row: dict, field: str) -> Decimal | None:
        value = row.get(field)
        return None if value in ("", None) else read_number(Decimal(value))

    @staticmethod
    def _read_code(row: dict, trade_date: date, records: dict) -> str:
        code = row.get("Code")
        if (
            row.get("Date") != str(trade_date)
            or not isinstance(code, str) or len(code) != 5
            or not code.isascii() or not code.isalnum()
            or code in records
        ):
            raise MarketDataError("J-Quants returned an unexpected date or issue code")
        return code
