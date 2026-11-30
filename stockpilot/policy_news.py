"""US regulatory news for a specified industry or market exposure."""
from datetime import timedelta
import json
import re
from urllib.parse import urlencode
from zoneinfo import ZoneInfo

from .company_news import with_excerpts

DEFAULT_QUERIES = {"72030": "automobiles tariffs", "83060": "bank capital requirements"}


def policy_news(cutoff, query, fetch):
    if not query:
        return [], ["米国の業種別政策の検索語未指定（--policy-query）"]
    end = cutoff.astimezone(ZoneInfo("America/New_York")).date() - timedelta(days=1)
    start = end - timedelta(days=29)
    params = {"conditions[term]": query, "conditions[publication_date][gte]": str(start),
              "conditions[publication_date][lte]": str(end), "order": "newest", "per_page": 5}
    url = "https://www.federalregister.gov/api/v1/documents.json?" + urlencode(params)
    data = json.loads(fetch(url))
    items, missing = [], []
    if data["count"] > 5:
        missing.append(f"該当{data['count']}件のうち最新5件を取得")
    for row in data["results"]:
        number = row["document_number"]
        day = row["publication_date"]
        if not str(start) <= day <= str(end) or not re.fullmatch(r"[A-Z0-9-]+", number):
            raise ValueError("Unexpected Federal Register record")
        pdf = row.get("pdf_url", "")
        if not pdf.startswith("https://www.govinfo.gov/") or not pdf.endswith(".pdf"):
            missing.append(f"{number}: 米政府の公表版PDFを確認できません")
            continue
        items.append(dict(id=f"fedreg:{number}", published_date=day, source=url,
                          original_url=pdf, title=row["title"], topics=["us_industry_policy"],
                          query=query, document_type=row["type"]))
    return with_excerpts((items, missing), fetch, cutoff, limit=2)
