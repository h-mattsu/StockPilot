from datetime import datetime, timedelta
import json
import unittest
from unittest.mock import Mock
from urllib.parse import parse_qs, urlparse

from stockpilot.analysis import ModelError
from stockpilot.company_news import listed_company_archive, mufg_releases, tdnet
from stockpilot.macro import macro_observations
from stockpilot.market import JAPAN
from stockpilot.review import review, WEIGHTS


class CompanyAnalysisTests(unittest.TestCase):
    def test_tdnet_cutoff_and_pagination(self):
        cutoff = datetime.now(JAPAN.timezone).replace(hour=12, minute=0, second=0)
        header = f"{cutoff:%Y年%m月%d日} に開示された情報"
        def row(hour, num):
            return (f'<tr><td class="kjTime">{hour}</td><td class="kjCode">83060</td>'
                    f'<td class="kjTitle"><a href="{num}.pdf">決算説明資料</a></td>'
                    '<td class="kjHistroy"></td></tr>')
        first = header + row("12:01", 3) + row("12:00", 2)
        first += f'''<div class="pager-R" onclick="pager('I_list_002_{cutoff:%Y%m%d}.html')"></div>'''
        fetch = Mock(side_effect=[first.encode(), (header + row("11:00", 1)).encode()])
        items, missing = tdnet(cutoff, fetch)
        self.assertEqual([r["id"] for r in items], ["tdnet:2", "tdnet:1"])
        self.assertEqual(missing, [])

    def test_issuer_day_only(self):
        cutoff = datetime(2025, 5, 2, tzinfo=JAPAN.timezone)
        rows = "".join(f'<dl class="m-indexlist_dl"><dt>2025年5月{d}日</dt><dd>'
                       f'<a href="/dam/pressrelease/2025/pdf/news-2025050{d}.pdf">合併</a></dd></dl>'
                       for d in (1, 2, 3))
        items, missing = mufg_releases(cutoff, lambda _: rows.encode())
        self.assertEqual(missing, [])
        self.assertEqual([i["available_from"] for i in items], [cutoff])

    def test_archive_keeps_only_requested_issue_and_prior_dates(self):
        form = '<form name="JJK010030Form" action="/tseHpFront/JJK010030Action.do"><input name="x.eqMgrCd" value="72030"></form>'
        rows = "".join(f'<tr id="1101_{n}"><td>{day}</td><td><a href="/disc/{code}/{n}.pdf">発表</a></td></tr>'
                       for n, (day, code) in enumerate([("2025/05/01", "72030"), ("2025/05/02", "72030"),
                                                        ("2025/05/01", "83060")]))
        detail = '<form name="JJK010040Form">' + rows + '</form>'
        fetch = Mock(side_effect=[form.encode(), detail.encode(), OSError("offline")])
        items, missing = listed_company_archive("72030", datetime(2025, 5, 2, tzinfo=JAPAN.timezone), fetch)
        self.assertEqual([i["id"] for i in items], ["tdnet:0"])
        self.assertTrue(missing)
        self.assertIsNotNone(fetch.call_args_list[1].args[0].data)

    def test_market_vintage(self):
        cutoff = datetime(2025, 5, 1, 8, tzinfo=JAPAN.timezone)
        def fetch(url):
            params = parse_qs(urlparse(url).query)
            self.assertEqual(params["realtime_end"], ["2025-04-29"])
            return json.dumps(dict(realtime_start="2025-04-29", realtime_end="2025-04-29",
                                   observations=[dict(date="2025-04-29", value="142.5")]))
        items, missing = macro_observations(cutoff, "example", fetch)
        self.assertEqual(len(items), 3)
        self.assertFalse(missing)

    def test_scores_require_evidence_and_keep_missing_unknown(self):
        evidence = dict(code="72030", as_of="2025-05-02T00:00:00+09:00",
                        sources={"prices": {"items": [{"id": "p"}]}})
        assessment = {k: dict(points=None, reason="材料不足", evidence_ids=[]) for k in WEIGHTS}
        assessment["technicals"] = dict(points=5, reason="出来高", evidence_ids=["p"])
        hold = dict(direction="hold", reason="欠損", evidence_ids=[])
        answer = dict(assessment=assessment, three_months=hold, six_months=hold,
                      upside_scenario="増益", downside_scenario="減益", priced_in="不明",
                      confidence_reason="材料不足")
        model = Mock()
        model.structured.return_value = answer
        result = review(evidence, model)
        self.assertIsNone(result["total_out_of_100"])
        self.assertEqual(result["assessed_maximum"], 10)
        assessment["technicals"]["evidence_ids"] = ["unknown"]
        with self.assertRaises(ModelError):
            review(evidence, model)
