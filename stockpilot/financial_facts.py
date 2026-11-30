"""Selected consolidated facts in an original TDnet earnings summary."""
from decimal import Decimal, InvalidOperation
from io import BytesIO
from zipfile import BadZipFile, ZipFile

from bs4 import BeautifulSoup

# Explicit tags avoid mixing parent-only figures, diluted EPS and operating metrics.
TAGS = {
    "BasicEarningsPerShareIFRS": "eps_yen", "NetIncomePerShare": "eps_yen",
    "EquityAttributableToOwnersOfParentPerShareIFRS": "book_value_per_share_yen",
    "NetAssetsPerShare": "book_value_per_share_yen",
    "ProfitToEquityAttributableToOwnersOfParentRatioIFRS": "roe_pct",
    "RateOfReturnOnEquity": "roe_pct",
    "ChangeInOperatingRevenuesIFRS": "revenue_growth_pct", "ChangeInNetSales": "revenue_growth_pct",
    "OperatingIncomeToOperatingRevenuesRatioIFRS": "operating_margin_pct",
}


def read_summary(url, fetch):
    try:
        with ZipFile(BytesIO(fetch(url))) as archive:
            files = [f for f in archive.infolist() if f.filename.startswith("XBRLData/Summary/")
                     and f.filename.lower().endswith("-ixbrl.htm")]
            if len(files) != 1 or files[0].file_size > 5_000_000:
                raise ValueError("決算サマリーを特定できません")
            page = BeautifulSoup(archive.read(files[0]), "html.parser")
    except BadZipFile as err:
        raise ValueError("XBRLのZIP形式を確認できません") from err
    facts = []
    for field in page.find_all("ix:nonfraction"):
        tag = field.get("name", "").split(":")[-1]
        metric = TAGS.get(tag)
        context = field.get("contextref", "")
        if not metric or context not in (
            "CurrentYearDuration_ConsolidatedMember_ResultMember",
            "CurrentYearInstant_ConsolidatedMember_ResultMember",
            "NextYearDuration_ConsolidatedMember_ForecastMember",
        ):
            continue
        pct = metric.endswith("_pct")
        unit = "pure" if pct else "jpypershares"
        if field.get("unitref", "").lower() != unit or field.get("scale") != ("-2" if pct else "0"):
            continue
        try:
            value = Decimal(field.get_text(strip=True).replace(",", ""))
        except InvalidOperation:
            continue
        if value.is_finite():
            facts.append(dict(metric=metric, context=context, tag=tag,
                              value=-value if field.get("sign") == "-" else value))
    return facts
