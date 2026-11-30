"""Company announcements and issuer releases for point-in-time research."""

from datetime import date, datetime, time, timedelta
from hashlib import sha256
from io import BytesIO
import re
from urllib.parse import urlencode, urljoin
from urllib.request import Request
from uuid import uuid4

import pypdfium2 as pdfium
from bs4 import BeautifulSoup
from pypdf import PdfReader
from pypdf.errors import DependencyError, PyPdfError

from .market import JAPAN

TDNET = "https://www.release.tdnet.info/inbs/"
TOPICS = {
    "presentation": ("決算説明", "決算補足", "プレゼンテーション", "事業計画及び成長可能性"),
    "strategy": ("中期経営計画", "中期計画", "新事業", "新規事業", "業務提携", "資本提携", "買収", "合併"),
    "guidance": ("業績予想", "業績目標", "業績修正"),
    "shareholders": ("配当", "自己株式", "株主優待"),
    "risk": ("下方修正", "特別損失", "不正", "調査委員会", "訴訟", "業績への影響"),
}


def topics(title):
    return [key for key, words in TOPICS.items() if any(word in title for word in words)]


def tdnet(cutoff, fetch, code=None):
    """Read the decision day's list across markets, retaining only unchanged rows."""
    day = cutoff.date()
    if day < datetime.now(JAPAN.timezone).date() - timedelta(days=30):
        return [], ["TDnet公開一覧の31日間の掲載期間外"]
    items, missing = {}, []
    page = 1
    while True:
        url = f"{TDNET}I_list_{page:03}_{day:%Y%m%d}.html"
        try:
            soup = BeautifulSoup(fetch(url), "html.parser", from_encoding="utf-8")
            header = soup.get_text(" ", strip=True)
            if f"{day.year}年{day.month:02}月{day.day:02}日" not in header and not re.search(
                rf"{day.year}年0?{day.month}月0?{day.day}日\s*に開示", header
            ):
                raise ValueError("一覧の日付を確認できません")
            rows = soup.select("td.kjCode")
            if not rows and "に開示された情報はありません" not in header:
                raise ValueError("一覧の形式を確認できません")
            for cell in rows:
                issue = cell.get_text(strip=True)
                if code and issue != code:
                    continue
                row = cell.parent
                stamp = row.select_one(".kjTime")
                link = row.select_one(".kjTitle a[href]")
                history = row.select_one(".kjHistroy")
                if not stamp or history is None:
                    missing.append("公表時刻・更新履歴を確認できない行を除外")
                    continue
                published = datetime.combine(day, time.fromisoformat(stamp.get_text(strip=True)), JAPAN.timezone)
                if published > cutoff:
                    continue
                if history.get_text(strip=True) or not link or row.select_one("del, s, strike"):
                    missing.append(f"{issue} {published:%H:%M} 更新・削除または原本未確認")
                    continue
                pdf = link["href"]
                if not re.fullmatch(r"\d+\.pdf", pdf):
                    missing.append(f"{issue} PDF識別子未確認")
                    continue
                title = link.get_text(strip=True)
                items[pdf] = dict(id=f"tdnet:{pdf[:-4]}", code=issue, title=title,
                                  topics=topics(title), published_at=published, source=url,
                                  original_url=urljoin(url, pdf))
            next_button = soup.select_one(".pager-R[onclick]")
            if not next_button or not re.search(r"I_list_\d+_\d+\.html", next_button["onclick"]):
                break
            page += 1
            if f"I_list_{page:03}_{day:%Y%m%d}.html" not in next_button["onclick"]:
                raise ValueError("ページ送りの順序を確認できません")
        except (ValueError, OSError) as err:
            missing.append(f"{url}: {err}")
            break
    return list(items.values()), missing


def mufg_releases(cutoff, fetch):
    """Date-only company releases become eligible the next local calendar day."""
    start = cutoff.date() - timedelta(days=30)
    items, missing = {}, []
    for year in range(start.year, cutoff.year + 1):
        url = f"https://www.mufg.jp/pressrelease/{year}/index.html"
        try:
            soup = BeautifulSoup(fetch(url), "html.parser", from_encoding="utf-8")
            rows = soup.select("dl.m-indexlist_dl")
            if not rows:
                raise ValueError("企業ニュース一覧を確認できません")
            for row in rows:
                dt = row.select_one("dt")
                match = re.fullmatch(r"(\d+)年(\d+)月(\d+)日", dt.get_text(strip=True)) if dt else None
                if not match:
                    raise ValueError("公表日を確認できない行があります")
                day = date(*map(int, match.groups()))
                if not start <= day < cutoff.date():
                    continue
                for link in row.select('dd a[href]'):
                    path = link["href"]
                    # Only dated original releases. Other links can point to mutable IR indexes.
                    if not re.fullmatch(rf"/dam/pressrelease/{year}/pdf/[^/]*{day:%Y%m%d}[^/]*\.pdf", path):
                        missing.append(f"{day} 日付付きの企業発表PDFを特定できない項目を除外")
                        continue
                    title = link.get_text(" ", strip=True).split("（PDF")[0].strip()
                    items[path] = dict(id=f"mufg:{path.split('/')[-1]}", code="83060",
                                       published_date=day, available_from=datetime.combine(
                                           day + timedelta(days=1), time.min, JAPAN.timezone),
                                       title=title, topics=topics(title), source=url,
                                       original_url=urljoin(url, path))
        except (OSError, ValueError) as err:
            missing.append(f"{url}: {err}")
    return sorted(items.values(), key=lambda i: i["published_date"], reverse=True), missing


def with_excerpts(result, fetch, cutoff, limit=5):
    items, missing = result
    # Keep every eligible headline. Budget PDF downloads independently of the index.
    order = sorted(items, key=lambda i: bool(i["topics"]), reverse=True)
    for item in order[:limit]:
        try:
            data = fetch(item["original_url"])
            reader = PdfReader(BytesIO(data), strict=False)
            if reader.metadata:
                modified = reader.metadata.modification_date
                if modified and (modified.date() >= cutoff.date() if modified.utcoffset() is None
                                 else modified > cutoff):
                    raise ValueError("PDF更新日時が締切以前と確認できません")
            pages = []
            for number, page in enumerate(reader.pages[:5], 1):
                excerpt = page.extract_text().strip()[:1400]
                if excerpt:
                    pages.append(dict(page=number, excerpt=excerpt))
            if not pages:
                raise ValueError("PDFテキストなし")
            item.update(pages=pages, sha256=sha256(data).hexdigest())
        except (OSError, ValueError, IndexError, PyPdfError, DependencyError) as err:
            missing.append(f"{item['id']} PDF: {err}")
    return items, missing


def listed_company_archive(code, cutoff, fetch):
    """Follow JPX's listed-company search form to the issue's dated archive."""
    search = f"https://www2.jpx.co.jp/tseHpFront/StockSearch.do?callJorEFlg=0&method=topsearch&topSearchStr={code}"
    soup = BeautifulSoup(fetch(f"{search}&_={uuid4().hex}"), "html.parser")
    form = soup.select_one('form[name="JJK010030Form"]')
    if not form or not any(field.get("value") == code for field in form.select('input[name$=".eqMgrCd"]')):
        raise ValueError("東証の検索結果で指定銘柄を確認できません")
    fields = {field["name"]: field.get("value", "") for field in form.select(
        'input[type="hidden"][name]:not([disabled])')}
    fields.update(mgrCd=code, BaseJh="BaseJh")
    action = form["action"]
    if not re.fullmatch(r"/tseHpFront/JJK010030Action\.do(?:;jsessionid=[\w.-]+)?", action):
        raise ValueError("東証の銘柄詳細フォームを確認できません")
    raw = fetch(Request(urljoin(search, action), data=urlencode(fields).encode()))
    page = BeautifulSoup(raw, "html.parser")
    if not page.select_one('form[name="JJK010040Form"]'):
        raise ValueError("東証の銘柄詳細ページを取得できません")
    start = cutoff.date() - timedelta(days=30)
    items = {}
    filings = []
    for row in page.select("tr[id]"):
        fields = row.find_all("td", recursive=False)
        if len(fields) < 2:
            continue
        stamp = fields[0].get_text(strip=True)
        if not re.fullmatch(r"\d{4}/\d{2}/\d{2}", stamp):
            continue
        day = date.fromisoformat(stamp.replace("/", "-"))
        if day >= cutoff.date():
            continue
        title = fields[1].get_text(" ", strip=True)
        if row["id"].startswith("hotei_") and "有価証券報告書" in title:
            anchor = fields[1].find("a", onclick=True)
            doc = re.search(r"'(S[0-9A-Z]{7})'", anchor["onclick"]) if anchor else None
            if doc:
                filings.append(dict(id=f"edinet:{doc[1]}", code=code, published_date=day,
                                    title=title, topics=["annual_filing"], source=search,
                                    original_url=f"https://disclosure2dl.edinet-fsa.go.jp/searchdocument/pdf/{doc[1]}.pdf"))
            continue
        if day < start:
            continue
        for anchor in fields[1].select("a[href]"):
            path = anchor["href"]
            match = re.fullmatch(rf"/disc/{code}/(\d+)\.pdf", path)
            if match:
                items[path] = dict(id=f"tdnet:{match[1]}", code=code, published_date=day,
                                   title=anchor.get_text(strip=True), topics=topics(title),
                                   source=search, original_url=urljoin(search, path))
    material, missing = with_excerpts((sorted(items.values(), key=lambda i: i["published_date"],
                                               reverse=True), []), fetch, cutoff)
    if filings:
        # Preserve corrections since the latest original annual filing.
        originals = [f["published_date"] for f in filings if "訂正" not in f["title"]]
        if originals:
            recent = [f for f in filings if f["published_date"] >= max(originals)]
            for filing in recent:
                try:
                    data = fetch(filing["original_url"])
                    pages = []
                    with pdfium.PdfDocument(data) as doc:
                        for index in range(min(len(doc), 60)):
                            page = doc[index]
                            value = page.get_textpage().get_text_bounded()
                            page.close()
                            match = re.search(r"事業等のリスク|対処すべき課題|経営環境", value)
                            if match:
                                offset = max(0, match.start() - 100)
                                pages.append(dict(page=index + 1, excerpt=value[offset:offset+1800]))
                                if len(pages) == 3:
                                    break
                    if not pages:
                        raise ValueError("先頭60ページにリスク・経営課題の該当箇所なし")
                    filing.update(pages=pages, sha256=sha256(data).hexdigest())
                except (OSError, ValueError, IndexError, PyPdfError, pdfium.PdfiumError) as err:
                    missing.append(f"{filing['id']} PDF: {err}")
            material.extend(recent)
    return material, missing
