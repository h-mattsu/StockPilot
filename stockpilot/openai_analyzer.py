"""OpenAI Responses API adapter for stock analysis."""

from dataclasses import asdict
from datetime import date
import json
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

from .analysis import Fact, LOOKBACKS, ModelError

DEFAULT_MODEL = "gpt-5-mini"

INSTRUCTIONS = """株式の値動きを日本語で分析してください。
入力の質問と数値を参照し、数値が支える解釈と、あれば反対材料を返してください。
入力の数値を根拠とし、値動きの原因や企業情報を推測で断定しないでください。
数値はアプリが根拠IDから表示するので、理由欄では解釈を説明してください。
根拠IDは入力の facts にある id を使ってください。
比較材料が必要なら request_history を選び、同じ銘柄の過去30日か90日の日足の
売買代金を依頼してください。取得済みの期間は再依頼しないでください。
判断できる場合は watch（注目）か outside（条件外）を選び、根拠IDを含めてください。
売買代金以外の追加材料が不可欠な場合は hold（保留）とし、不足材料を説明してください。
request_history の場合だけ lookback_days を設定し、それ以外は null を返してください。"""

SCHEMA = {
    "type": "object",
    "properties": {
        "decision": {"type": "string", "enum": ["watch", "outside", "hold", "request_history"]},
        "reason": {"type": "string"},
        "lookback_days": {"type": ["integer", "null"], "enum": [*LOOKBACKS, None]},
        "evidence_ids": {"type": "array", "items": {"type": "string"}},
        "counter_evidence_ids": {"type": "array", "items": {"type": "string"}},
    },
    "required": ["decision", "reason", "lookback_days", "evidence_ids", "counter_evidence_ids"],
    "additionalProperties": False,
}


class OpenAIStockAnalyzer:
    def __init__(self, api_key: str, model: str = DEFAULT_MODEL):
        self._api_key = api_key
        self._model = model

    def evaluate(
        self, code: str, trade_date: date, question: str, facts: tuple[Fact, ...],
        *, timeout: float
    ) -> object:
        content = {"code": code, "trade_date": trade_date, "question": question,
                   "facts": [asdict(fact) for fact in facts]}
        return self.structured(content, INSTRUCTIONS, SCHEMA, "stock_analysis", 2048, timeout)

    def structured(self, content, instructions, schema, name, token_limit, timeout):
        body = {
            "model": self._model,
            "store": False,
            "max_output_tokens": token_limit,
            "instructions": instructions,
            "input": json.dumps(content, default=str, ensure_ascii=False),
            "text": {"format": {"type": "json_schema", "name": name,
                                "strict": True, "schema": schema}},
        }
        request = Request(
            "https://api.openai.com/v1/responses",
            data=json.dumps(body, ensure_ascii=False).encode(),
            headers={"Authorization": f"Bearer {self._api_key}", "Content-Type": "application/json"},
        )
        try:
            with urlopen(request, timeout=timeout) as response:
                payload = json.load(response)
        except HTTPError as error:
            error.close()
            raise ModelError(f"OpenAI API が HTTP {error.code} を返しました。") from None
        except URLError as error:
            if isinstance(error.reason, TimeoutError):
                raise TimeoutError from error
            raise ModelError("OpenAI API に接続できませんでした。") from error
        except TimeoutError:
            raise
        except (OSError, ValueError) as error:
            raise ModelError("OpenAI API の応答を読み取れませんでした。") from error

        if not isinstance(payload, dict) or payload.get("status") != "completed":
            raise ModelError("OpenAI API の分析が完了しませんでした。")
        try:
            parts = [part for item in payload["output"] if item["type"] == "message"
                     for part in item["content"]]
            if any(part["type"] == "refusal" for part in parts):
                raise ModelError("モデルが分析の依頼を拒否しました。")
            texts = [part["text"] for part in parts if part["type"] == "output_text"]
            if len(texts) != 1:
                raise ValueError("Expected one structured result")
            return json.loads(texts[0])
        except (KeyError, TypeError, ValueError) as error:
            raise ModelError("モデルの分析結果を読み取れませんでした。") from error
