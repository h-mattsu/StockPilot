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
| 同上（翌日 9:00 前まで） | `python -m stockpilot forward commit` | `ledger/<日付>/decision.json`（4戦略の目標株数。翌営業日の始値で約定）と `seal.json`（確定時の各ファイルのハッシュ） |
| 5営業日ごと（自動） | `python -m stockpilot forward score` | `scorecard.json`（満期の予測誤差・方向的中・銘柄の順位相関・戦略別の資産推移。12/4 以降の自動判断だけの集計は `summary_automated`）。台帳の実体と同じ `records/<台帳>/` に書く。採点に使った株価・配当・カレンダーは、内容のハッシュを名前にした `scores/market-<ハッシュ>.json` に一度だけ書き、`data_basis.market_file` がその名前とハッシュを示す |

- 保存した `input.json`・`context.json`・`ai.json`・`decision.json`・`seal.json` は上書きしない。CLIも上書きを拒否する。
- `news.json` と `ai.json` の書き方は [予測・判断の検証スキル](../../.claude/skills/stockpilot-forecast-review/SKILL.md) の「前向きの判断でニュースを集める」。`forward commit` がニュースの時刻・出典・要約の長さと根拠IDを検査し、`news.json`・`context.json` のハッシュを `decision.json` に残す。
- 保有株数と現金は保存しない。毎回、固定した判断と価格からの再計算で求める。
- 比較する戦略：単純保有（初日に等配分）、TOPIX連動（1306）、定量のみ、AI併用。費用・制約・約定条件は同じ。
- `forward commit` は `news.json` と `ai.json` の両方を求める。AI 判断なし（`ai_missing: true`、AI併用は新規購入を見送る）で固定できるのは、判断日の 21:00 以降に `--ai-missing` を付け、`news.json`・`ai.json` がない場合だけで、日次記録の最後のフォールバックが使う。`decision.json` の `mode` は `normal` か `ai_missing`。
- `decision.json` は、組み立てた後、公開する直前の時刻で翌営業日の寄付き前かを確かめ、一度だけ作る（既にあれば失敗）。入力・設定・予定・ニュース・AI のハッシュを持つ。書き込み（fsync）を終えた後にもう一度時刻を確かめ、続けて `seal.json`（その日の全ファイルのハッシュと封印時刻）を作り、その書き込み後も寄付き前であることを確かめる。どちらかで寄付きを過ぎたら両方を取り消す。`seal.json` のない日は未確定で、採点も売買もしない。
- 新しい日は `context.json`・`config_sha256` と、`decision.json` の全項目（4戦略それぞれの保有・目標・売買の銘柄がそろい、株数が0以上の数値で、売買の種類が保有と目標から導けること。入力の設定に照らして、各戦略が対象の銘柄だけを持つこと。目標は売買単位の倍数でなくてよい：約定は差分を単位ごとに行い、株式併合後の端株の保有も正規）を必須とし、`forward commit` も作った判断を同じ検査に通してから公開する。日付・翌営業日・時刻の順序（データ締切 ≤ `prepared_at` ≤ 予定の作成 ≤ 確定）を検査する。12/1〜12/8 の既存の日（v1 5日・v2 3日）だけは、当時の形式（`seal.json` なし、`config_sha256` なし、12/1 は `context.json` なし）を例外として受け入れる。これらは原本と1バイトも違わないことを確かめてある。例外を当てるかどうかと台帳の版は、日のファイルの自己申告ではなく、台帳の `config.json`（コードのリポジトリ。ないとエラー）の版で決め、ファイルの版が違えばエラーにする。旧形式の原本のコミットが取得できない環境（浅い clone など）では「原本不足」のエラーになる。
- `forward score` は、各ファイルを git に最初に記録した版（原本）と比べ、違えば日付とファイル名を示すエラーにする（12/1・12/2・12/4 はコードのリポジトリにあった頃の記録が原本）。その日のすべてのファイル（`seal.json` を含む）の原本の記録時刻が寄付き前の日（`proof: proven`）だけ予想を採点する。一部のファイルが未記録なら `unrecorded`（`unrecorded_files`）、寄付き後に記録されたものがあれば `recorded_after_open` として `unproven` に残す。記録時刻は記録用リポジトリの git のコミッター時刻で、外部が受領した時刻ではない（`proof_basis`）。git に記録済みのファイルや日付フォルダが作業ツリーから消えていれば、未確定ではなくエラーにする（採点する日は、作業ツリーと git の HEAD の日付フォルダの和集合）。
- 後の判断はその前の日の売買を前提に作られているため、`unproven` の日も売買の再計算には含める（`portfolio.unproven_days`）。`portfolio.comparison` は資産再計算の品質を示す。確定したすべての日が git の記録で `proven`、再計算が判断時の保有と一致し、始値欠損で失効した注文がなく、全戦略の累積収益率と最大ドローダウンが出せ、v2 では各日が v1 と `match`（`forward.shared_state`）のときだけ `formal` で、それ以外は `reference` と理由（`comparison_reasons`）を示す。戦略の採否の比較には `formal` のときだけ使う。CLI の出力にも表示する。採否基準（20・120営業日など）に達したかの判定は別で、まだ自動化していない（journal の基準を満期後に照合する）。
- 順位相関の「全日」の分母は、カレンダーで満期を迎えたすべての採点日。予想がない日（`no_forecast_days`）、1銘柄でも価格かベンチマークが欠けた日（`no_outcome_days`。残りの銘柄の順位が当たっていても数えない）、全銘柄の予想か実績が同じ日（`not_computable`）は、プラスの日に数えない。満期はカレンダーで決め、最終日に一部の銘柄の価格がないだけでは期間を縮めない（全銘柄の価格がまだ公表されていない最終日だけ外す）。実績が1件もない期間も、満期日があれば 0/N として出す。`decision.json` のない日、封印のない日、入力を作れなかった日（フォルダのない営業日）は `unconfirmed` に理由を残す。満期前・実績なしの件数は `summary` の `pending` に出す。
- ニュース収集から `forward commit` までは、日次記録（[launchd](../../scripts/launchd/README.md)）が Claude Code をヘッドレスで起動して行う。検査に通らなければエラーを渡して1回だけ直させ、それでも通らなければ `data/agent-rejected/` に移す。21:00 の再試行か手動で、同じ手順をやり直せる。

## 判断のない日

翌営業日の寄付きまでに固定できなかった日は、後から埋めない。その日は判断がなく、前の判断の保有をそのまま翌日へ持ち越す。

| 日付 | 台帳 | 理由 |
| --- | --- | --- |
| 2026-12-03 | v1（v2 は 12/4 開始） | `forward prepare` が入力を作れなかった。調整期間の開始日（4年前の 2022-12-03）が土曜日で、J-Quants が翌営業日の銘柄一覧を返し、日付の照合で失敗した。12/4 の寄付き後に `d7409d4` で修正したため、12/3 分は固定できなかった。12/2 の判断の保有を 12/4 の判断まで持ち越している。順位付けとスイングの台帳は 12/3 も記録済み。 |

## 配当・分配金

- 個別株の配当は J-Quants の財務サマリーから、権利落ち日に税引前の金額で現金に計上する。
- J-Quants にない ETF の分配金（1306 は1月・7月の10日決算）は、金額が公表されたら [dividends.json](dividends.json) に `{"ex_date": "YYYY-MM-DD", "amount_yen": 金額, "source": "出典"}` を追記する。実際の受取額なので、追記しても固定済みの判断は変わらない。
- `scorecard.json` の `outcomes` は、株価のみの `actual_pct`・`excess_pct` と、配当込みの `total_pct`・`excess_total_pct` を並べる。予想（`forecast_pct`・`quant_pct`）は株価の騰落率として照合する。`summary` の `mae_ai`・`mae_quant_on_ai_rows`・`mae_zero_on_ai_rows`・`rank_ic_*` は、AI の数値予想と定量予想がそろう同じ行（`compared_count`）で比べ、`ai_forecast_rate` と `ai_excluded`（`ai_missing`・`abstained`・`not_recorded`）で除いた件数を示す。`mae_quant`・`mae_zero` は定量予想のある全行。方向の的中は、実績 0% を上昇・下落どちらの予想でも外れとする（`flat_actual`）。

## 改善の進め方

1. 採点結果から、ずれの傾向を [journal.md](journal.md) に記録する。
2. ルール変更案は、採用基準（比較期間・比較相手・必要な改善幅）を結果を見る前に journal に書く。
3. 未使用の期間、または今後の前向きデータで、変更前のルールと並べて採点する。
4. 基準を満たしたものだけをコード（`RULE_VERSION` を更新）またはSKILLに反映する。少数例からルールを作らない。

設定は [config.json](config.json)。2026-12-04 からは、売買単位だけを1株にした [v2](../forward-v2/README.md) を並べて記録している。判断（`news.json`・`ai.json`）は自動実行だけが書き、人や会話中のエージェントは書かない（[journal.md](journal.md) の「2026-12-04 宣言」）。
