# 前向き検証（日次の判断台帳）

2026-12-01 から、実際の相場で毎営業日の判断を保存し、満期が来たものを実績と照合する。判断日は Claude の知識の締切（2026-06）より後なので、記憶による事後情報は混入しない。

## 毎営業日の手順

| 時刻（JST） | 手順 | 出力 |
| --- | --- | --- |
| 17:00 以降 | `python -m stockpilot forward prepare` | `ledger/<日付>/input.json`（設定と入力のハッシュ付き） |
| 17:00 以降 | `python -m stockpilot forward context` | `ledger/<日付>/context.json`（日銀・FOMC・米国と日本の CPI・雇用統計・SQ と、各銘柄の推定決算日を、何営業日後かで示す。予定の出典は [market-events](../market-events/events.json)） |
| 17:00 以降 | `python -m stockpilot screen-ledger record` → `verify` | [全銘柄の順位](../screen-ledger/README.md)（`records/screen-ledger/<日付>.json`） |
| 17:30 の記録に続けて（自動） | AI エージェントが社会・業種・銘柄のニュースを集める（調べた範囲と記事の出典・公表時刻・取得時刻・自分の言葉の要約） | `ledger/<日付>/news.json` |
| 同上 | AI エージェントが入力と context・news だけを読み、銘柄ごとの `view`・理由・根拠ID・5〜120営業日の予想騰落率を書く | `ledger/<日付>/ai.json` |
| 同上（翌日 9:00 前まで） | `python -m stockpilot forward commit` | `ledger/<日付>/decision.json`（4戦略の目標株数。翌営業日の始値で約定） |
| 随時 | `python -m stockpilot forward score` | `scorecard.json`（満期の予測誤差・方向的中・銘柄の順位相関・戦略別の資産推移。12/4 以降の自動判断だけの集計は `summary_automated`） |

- 保存した `input.json`・`context.json`・`ai.json`・`decision.json` は上書きしない。CLIも上書きを拒否する。
- `news.json` と `ai.json` の書き方は [予測・判断の検証スキル](../../.claude/skills/stockpilot-forecast-review/SKILL.md) の「前向きの判断でニュースを集める」。`forward commit` がニュースの時刻・出典・要約の長さと根拠IDを検査し、`news.json`・`context.json` のハッシュを `decision.json` に残す。
- 保有株数と現金は保存しない。毎回、固定した判断と価格からの再計算で求める。
- 比較する戦略：単純保有（初日に等配分）、TOPIX連動（1306）、定量のみ、AI併用。費用・制約・約定条件は同じ。
- `ai.json` が無い日は、AI併用の新規購入を見送る（`ai_missing: true`）。
- ニュース収集から `forward commit` までは、日次記録（[launchd](../../scripts/launchd/README.md)）が Claude Code をヘッドレスで起動して行う。検査に通らなければエラーを渡して1回だけ直させ、それでも通らなければ `data/agent-rejected/` に移す。21:00 の再試行か手動で、同じ手順をやり直せる。

## 判断のない日

翌営業日の寄付きまでに固定できなかった日は、後から埋めない。その日は判断がなく、前の判断の保有をそのまま翌日へ持ち越す。

| 日付 | 台帳 | 理由 |
| --- | --- | --- |
| 2026-12-03 | v1（v2 は 12/4 開始） | `forward prepare` が入力を作れなかった。調整期間の開始日（4年前の 2022-12-03）が土曜日で、J-Quants が翌営業日の銘柄一覧を返し、日付の照合で失敗した。12/4 の寄付き後に `d7409d4` で修正したため、12/3 分は固定できなかった。12/2 の判断の保有を 12/4 の判断まで持ち越している。順位付けとスイングの台帳は 12/3 も記録済み。 |

## 配当・分配金

- 個別株の配当は J-Quants の財務サマリーから、権利落ち日に税引前の金額で現金に計上する。
- J-Quants にない ETF の分配金（1306 は1月・7月の10日決算）は、金額が公表されたら [dividends.json](dividends.json) に `{"ex_date": "YYYY-MM-DD", "amount_yen": 金額, "source": "出典"}` を追記する。実際の受取額なので、追記しても固定済みの判断は変わらない。
- `scorecard.json` の `outcomes` は、株価のみの `actual_pct`・`excess_pct` と、配当込みの `total_pct`・`excess_total_pct` を並べる。予想（`forecast_pct`・`quant_pct`）は株価の騰落率として照合する。

## 改善の進め方

1. 採点結果から、ずれの傾向を [journal.md](journal.md) に記録する。
2. ルール変更案は、採用基準（比較期間・比較相手・必要な改善幅）を結果を見る前に journal に書く。
3. 未使用の期間、または今後の前向きデータで、変更前のルールと並べて採点する。
4. 基準を満たしたものだけをコード（`RULE_VERSION` を更新）またはSKILLに反映する。少数例からルールを作らない。

設定は [config.json](config.json)。2026-12-04 からは、売買単位だけを1株にした [v2](../forward-v2/README.md) を並べて記録している。判断（`news.json`・`ai.json`）は自動実行だけが書き、人や会話中のエージェントは書かない（[journal.md](journal.md) の「2026-12-04 宣言」）。
