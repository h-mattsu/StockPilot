# コマンドと機能の詳細

[README](../README.md) から移した、各コマンドの使い方とルールの詳細。全体の構成は [アーキテクチャ](design/architecture.md)、毎日の流れは [シーケンス](design/sequence.md) を参照。

## コマンド一覧

すべて `python -m stockpilot <コマンド>` で実行し、結果は JSON で返します。AI の判断は、エージェントが書いた JSON を `--assessment` などで検証して使います。アプリからモデル API を直接呼ぶ経路（`analyze` と、`--assessment` なしの `review`・`decision`）は任意で、現在の実装は OpenAI 用だけです。

| 目的 | コマンド | 説明 |
| --- | --- | --- |
| 前向き検証 | `forward prepare｜commit｜score` | 日次の判断台帳 |
| | `screen-ledger record｜verify｜score` | スクリーニング順位の台帳 |
| | `swing-ledger record｜score` | スイングの型のシグナルの台帳 |
| | `python -m stockpilot.picks check｜score` | 外部推奨の台帳 |
| 候補を探す | `scan` | 当日の値動きと売買代金から候補と監視リストの更新案を出す |
| | `screen` | 予算内で買える銘柄を4指標で順位付けする |
| | `events` | TDnet の重要な見出しから候補を探す |
| 材料を揃える | `research` | `scan` の候補の財務・同業比較・出来高を取得する |
| | `evidence` | 判断日時までの日足・決算・修正・政策などを出典付きで取得する |
| | `quantify` | 判断日の定量入力を作る |
| 判断する | `decision` | 新規購入と保有の継続を評価する。`--assessment` で AI の判断 JSON を検証する |
| | `portfolio` | 現金・費用・集中・下振れを含めて配分案を比べる |
| | `review` | 保存した材料 JSON を評価する。`--assessment` で AI の評価 JSON を検証する |
| | `holdings add｜fill｜sell｜plan｜check｜alerts｜show｜precheck` | 実際の保有銘柄を記録し、毎日のルール確認を出す。買う前の確認（[下記](#実際の保有銘柄の確認holdings)） |
| | `account record｜flow｜report｜show` | 月末の口座の総額と入出金から、口座全体の成績と ETF を持ち続けた場合を比べる（[下記](#口座全体の成績account)） |
| | `watchlist add｜remove｜show` | 前もって決めた条件を満たしたときだけ買う監視リスト。保有の確認と一緒に毎日照合する（[下記](#監視リストwatchlist)） |
| | `analyze` | アプリからモデル API を呼んで1銘柄を分析する（任意。現在は OpenAI 用、実キーでは未確認） |
| 過去で検証する | `backtest-inputs`・`backtest` | 固定した入力と AI 判断で日次売買を再生する |
| | `backtest-diagnostics freeze｜score` | 5営業日の比較を固定・採点する |
| | `screen-backtest` | 候補スクリーニングを過去の日付で再生する |
| | `plan-test history｜forward` | 今の売買のルール（上位20銘柄、+10%・−8%・20営業日）を ETF と比べる。`history` は未使用の過去、`forward` は毎日固定した順位での仮想売買（[手順と結果](analysis/plan-test/README.md)） |
| | `swing fetch｜run` | スイングの型を全銘柄で再生する |
| | `exit-rules` | 損切り・20営業日の見直し・地合いの条件を、スクリーニングの過去の上位銘柄で比べる（[結果](analysis/exit-rules/README.md)） |
| | `revision-exit` | 業績予想の大幅な下方修正で売って ETF に乗り換えるルールを、未使用の期間で検証する（[結果](analysis/revision-exit/README.md)） |

テストは `python -m unittest discover -s tests` で実行します。

## 市場スキャン

初版は東証プライムの国内普通株を対象に、J-Quants API V2 の取引カレンダー・銘柄一覧・日足を使います。大引けは 15:30、日足の配信目安は 16:30 頃です。StockPilot は配信の余裕をみて 17:00 JST から当日分を確認します。休場日はスキップし、当日分が空なら取得待ちとして返します。 [東証の立会時間](https://www.jpx.co.jp/equities/trading/domestic/01.html) · [J-Quants の更新タイミング](https://jpx-jquants.com/en/spec/data-update) · [プラン別の取得範囲](https://jpx-jquants.com/ja/spec/data-spec)

| 判定 | 初版のルール |
| --- | --- |
| 追加候補 | 調整後の前営業日比が絶対値で 3% 以上、当日の売買代金が 1 億円以上。既存銘柄を除き、騰落率の絶対値、売買代金の順で上位 10 件まで。同率・同額なら銘柄コード順。 |
| 継続 | 騰落率の絶対値が 1% 以上、売買代金が 5,000 万円以上。 |
| 解除 | 評価に必要なデータが揃い、継続条件のいずれかを下回る場合。または銘柄一覧で対象市場・商品区分から外れたことを確認できた場合。 |
| 保留 | 比較に必要な価格や銘柄情報が欠ける場合。既存銘柄は次回の見直しまで監視を継続。 |

騰落率には、前営業日の終値に当日の調整係数を掛けた値を使います。たとえば 1 株が 2 株に分割され、終値が 1,000 円から 500 円になった場合、騰落率は 0% です。しきい値と件数は初期値です。 [J-Quants の調整済み株価の計算方法](https://jpx-jquants.com/ja/spec/eq-bars-daily/adj)

次は過去日と既存銘柄を指定する例です。日付を省略すると JST の当日を使い、`--watch` を省略すると空の監視リストから候補を探します。

```bash
python -m stockpilot scan --date 2026-08-03 --watch 7203 --watch 6758
```

CLI は追加候補と既存銘柄の更新案を JSON で返します。候補ゼロなら `completed` で追加候補が空になり、休場・取得待ち・全銘柄の評価不能・取得エラーにはそれぞれ別の状態を返します。

## 中期の候補スクリーニング

`screen` は東証プライム全体から、1単元（100株）が予算内に収まる銘柄を4指標（モメンタム・予想修正・割安・収益性）の等ウェイト順位で並べ、上位20銘柄を返します。過去検証では採用基準を満たさなかったため、調べる候補の一覧として使います。詳細と検証結果は [候補スクリーニング](analysis/candidate-screen/README.md) を参照してください。

既定は `candidate-screen-v2` です。会社予想の純利益が経常利益（無ければ営業利益）を上回る銘柄は、上回った分を資産売却益などの一時的な利益とみなし、割安と収益性をその分だけ割り引きます。補正した銘柄には `one_off` が付きます。v1 の順位は `--rule v1` で出せます。日次のスクリーニング台帳は v1 のまま記録します。

```bash
python -m stockpilot screen --date 2026-12-01 --max-lot-yen 900000
# スタンダードも含めて順位をつけ、指定銘柄の順位か除外理由を requested に出す
python -m stockpilot screen --date 2026-12-01 --market prime --market standard --min-turnover-yen 0 --code 1662
```

`--market` を付けない場合の対象は東証プライムだけです。スタンダードを含めた順位は銘柄を比べる参考で、予測力は検証していません。

2026-12-01 からは、全銘柄の順位を毎営業日 `screen-ledger record` で固定し、`screen-ledger score` で実績と照合しています。手順と判定基準は [スクリーニング順位の前向き台帳](screen-ledger/README.md) を参照してください。

## 候補銘柄の材料を取得

`research` は取引日のスキャン結果から候補を選び、次の材料を JSON で返します。OpenAI のキーは不要です。

```bash
python -m stockpilot research --date 2026-08-03 --code 3176
```

- **財務情報**　直近30暦日の財務サマリーから開示番号、公表日時、対象期間、実績・会社予想を取得します。同じ事業年度・連結区分・指標について、直前に公表された予想と比較します。
- **同業・市場比較**　スキャンで取得済みの日足と33業種コードを使い、対象銘柄を除く同業および東証プライムの国内普通株の等ウェイト平均と比較します。
- **株価・出来高**　直近5営業日の騰落率と、当日の出来高が前20営業日の平均の何倍かを計算します。必要な値が欠ける場合は結果を `null` にします。

`--code` を省くと追加候補すべてを対象にします。API の利用上限に達した場合は待機して再試行し、取得できない項目は銘柄ごとに理由を返します。

財務サマリーの夜間反映を見込み、翌暦日の 01:00 JST を分析の基準とし、対象の取引日までに公表された情報を取り込みます。JSON には基準時刻と取得を始めた時刻を含めます。過去の配信時刻や上書き前の開示内容は再現できないため、過去分には目安として記録します。 [J-Quants の財務仕様](https://jpx-jquants.com/ja/spec/fin-summary) · [データ更新の案内](https://jpx-jquants.com/ja/help/data)

任意の銘柄について判断日時を指定する場合は `evidence` を使います。判断日時までの日足・直近の決算と修正・過去30暦日の日銀金融政策決定文を、出典と欠損理由付きで返します。終了コード1でも、部分的に取得した JSON を読めます。設計は [判断日時を指定した取得](design/as-of-analysis.md) を参照してください。

```bash
python -m stockpilot evidence --code 8306 --as-of 2025-05-01T23:59:00+09:00 > evidence.json
```

## 新規・保有の判断と資産配分

`evidence` で材料を揃え、`decision` で新規購入と保有を評価し、`portfolio` で現金・費用・下振れを含めた日次の候補を比較します。AI の判断 JSON は `--assessment` で検証します。[実行方法・検証結果](analysis/portfolio-validation/README.md)

## スイング・中期の日次バックテスト

1営業日1回の判断を想定しています。定量値を `quantify` で再現し、AIの定性評価と統合します。設定で、予想PER・PBR・配当利回り・決算進捗率・次の決算日と権利落ち日の推定を入力に加え、配当込みで成績を照合できます。`evidence` も同じ材料を出力します。需給（信用残・空売り・投資部門別）と、判断から約定までの米国市場の動き（寄付前に新規購入を取り消す任意の設定を含む）も加えられます。`backtest` は次の取引日始値で売買を模擬し、5・10・20・60・120営業日の個別予測と、日次運用の実績を照合します。[実行方法・検証結果](analysis/daily-backtest/README.md)

## スイングの型の検証

ブレイクアウト・上昇トレンドの押し目・ギャップアップの継続という3つの型を、仕掛け・損切り・手仕舞い・保有上限まで機械的に定義しました。東証の全普通株で 2022-09〜2026-11 のトレードを模擬し（逆指値のギャップ約定・ストップ高安・費用を含む）、3つとも事前に決めた採用基準を満たしませんでした。[事前条件と結果](analysis/swing-setups/README.md)

```bash
python -m stockpilot swing fetch   # 全銘柄の日足を data/swing/ に保存（git 外、約35分、1回だけ）
python -m stockpilot swing run     # results.json と trades.csv を出力
```

2026-12-01 からは、v1 の3つの型と、改良案の A2（TOPIX が SMA200 より上のときだけ）・C2（損切りを 2×ATR20 に変更）のシグナルを [スイングの前向き台帳](swing-ledger/README.md) に毎営業日記録しています。改良案は過去の結果を見て考えたものなので、前向きのデータだけで判定します。[v2 の事前条件](analysis/swing-setups/protocol-v2.md)

## アプリから直接モデルを呼ぶ分析（任意、未確認）

日々の分析は、AI エージェントが保存済みの入力を読んで JSON に書く方法で行っており、この経路は使っていません。実キーでの応答も確認していません。モデルの呼び出しは `structured(content, instructions, schema, name, token_limit, timeout)` を持つアダプターで差し替える構成で、現在あるのは OpenAI 用（[openai_analyzer.py](../stockpilot/openai_analyzer.py)）だけです。

現在のアダプターは J-Quants の日足と OpenAI の Responses API を使います。OpenAI API キーを発行し、ルートの `.env` に `OPENAI_API_KEY` として保存します。既定モデルは `gpt-5-mini` で、`STOCKPILOT_OPENAI_MODEL` で Structured Outputs 対応モデルに変更できます。 [OpenAI API のクイックスタート](https://developers.openai.com/api/docs/quickstart) · [Structured Outputs](https://developers.openai.com/api/docs/guides/structured-outputs)

```bash
python -m stockpilot analyze 7203 --date 2026-08-03 --question '値動きと売買代金から、どこに注目すべき？'
```

Python が分析の基準日と数値を揃え、モデルが注目点・反対材料・追加取得の要否を返します。追加取得は同じ銘柄の過去 30 日または 90 日の日足に限り、取得済み期間を除きます。日足から比較用の平均売買代金を計算し、再分析に渡します。日付を指定する場合は J-Quants の契約範囲内の取引日を選んでください。

結果の JSON には判定、理由、参照した数値と対象期間、追加取得履歴が入ります。Python は根拠 ID が実際の入力に含まれることを検証し、表示する数値は取得・計算済みデータから組み立てます。追加取得 2 回または分析開始から 60 秒の上限、材料不足、応答の検証失敗などでは `hold` と理由を返します。

## 市場設定と今後の拡張

日足と売買代金は市場の現地通貨で扱います。日本向けの通貨・タイムゾーン・日足取得開始時刻・監視のしきい値を [市場設定](../stockpilot/market.py) にまとめ、スキャンと個別分析に渡します。J-Quants 固有の銘柄コード・市場区分・レスポンス形式は [取得処理](../stockpilot/jquants.py) で変換します。モデルの呼び出しは `StockAnalyzer` を介して差し替えられます。

海外株式は今後の課題です。追加時は対象市場のデータ取得元と取引カレンダーを選び、取引セッション（短縮取引を含む）、日足の配信時刻、現地通貨での売買代金の定義としきい値を確認します。

## 実際の保有銘柄の確認（holdings）

利用者が実際に買った銘柄を記録し、毎営業日1回、買ったときに決めたルールで確認します。保有の記録は個人の情報なので `data/holdings/holdings.json`（Git には入れない）に置きます。確認は報告だけで、注文はしません。前向き検証の台帳とは別のものです。

```bash
python -m stockpilot holdings add --code 1961 --shares 20 --date 2026-12-09 --name 三機工業 \
  --reason "工事採算の改善と受注増で上方修正" --break "受注・利益の下方修正" \
  --target-pct 8 --stop-pct -5 --max-sessions 15                  # 売りの条件（必須）
python -m stockpilot holdings plan --code 8154 --target-pct 8 --stop-pct -5 --max-sessions 15
                                                                   # 条件のない保有に一度だけ付ける（変更は拒否）
python -m stockpilot holdings fill --code 1961 --price 2518     # 約定価格（未入力の間は買付日の始値で計算）
python -m stockpilot holdings sell --code 1961 --price 2700 --date 2027-03-05
python -m stockpilot holdings fill --code 1961 --price 2632 --bought-on 2026-12-10   # 同じ銘柄を別の日にも買ったときは、どの買付かを買付日で選ぶ
python -m stockpilot holdings check --date 2026-12-09           # 17時以降。data/holdings/reports/<日付>.md に出力
python -m stockpilot holdings alerts                            # 最新の確認のうち、対応が必要なことだけを1回だけ出す（通知用）
python -m stockpilot holdings show
python -m stockpilot holdings precheck --code 5857 --shares 30 --price 3400 --cash 400000   # 買う前の確認（注文はしない）
```

確認する項目
- 売りの条件（買うときに決めた利益確定・損切り・期限）：引けの損益率が利益確定以上・損切り以下、または保有が期限の営業日数に達したら知らせる（期限の2営業日前から「近い」）。売るなら翌営業日の寄付きになる。条件のない保有は「未設定」と知らせる。条件は利用者が決めたもので、検証していないことを報告に書く
- 損益率（分割調整後）と、同じ日の始値で TOPIX（1306）を買った場合との差
- 価格のルール：終値で −15% 以下なら「見直し」、−20% 以下なら「売りのルールに該当」（`rules` で変更可）
- 保有日数と、20・60営業日の見直しの時期（2営業日前から知らせる）
- 次の決算発表日の推定（5営業日前から知らせる）
- 前回の確認以降の TDnet の開示。業績修正・特別損失などは「要確認の開示」とする
- 市場の状況（参考）：今後5営業日の日銀・FOMC・米日 CPI・米雇用統計・SQ（[予定の一覧](market-events/events.json)。米国の予定は翌営業日に反映として数える）、TOPIX の終値と25日・200日平均との位置、確認の時点でわかっている直近の S&P500・NASDAQ・VIX・ドル円（FRED。公表が遅れるので各値の日付を併記し、ドル円は1週間ほど遅れることがある）。売りの条件や通知には使わない。これを使うルールは検証で採用されていない（[TOPIX の200日平均](analysis/exit-rules/README.md)・[ドル円](analysis/fx-review/README.md)・[前夜の米国株](analysis/overnight-guard/README.md)）。取得できない部分は「取得できなかったもの」に出し、確認そのものは止めない

比べる相手は TOPIX 連動 ETF（1306）で、ETF の分配金と株の配当を両方とも含める（費用・税は両方とも含めない）。報告の最初に「対応が必要」（売る条件への到達、確認が必要な開示、監視銘柄の買う条件・やめる条件）を出し、成績は次の3つに分ける（[事前に決めた基準](analysis/real-holdings/protocol.md)）。

- **ETF との比較**（`account`）：買付ごとに、個別株の損益（円、配当込み）と、同じ日に同じ金額の ETF を買い、同じ日に売った場合の損益を出して合計する。売って買い直したお金を新しい元手として数えない。％は「同時に入れた金額の最大」に対する値で、元手の額は入力しなくてよい。待機中の現金はどちらにも数えない。
- **選び方**（`selection`・`scorecard`）：売った買付も持ち続けたとみなし、20・60営業日に初めて達した日の ETF 比を、その日の報告に固定する。20営業日に達した買付が20件以上・買付日が10日以上になったら「最初の点検」を出す。点検を満たしても、選び方の力は認定しない。
- **売り終わった取引**（`trades`）：損益率と、同じ買付日の始値から売却日の始値まで ETF を持った場合（分配金込み）を並べ、勝率・平均の勝ち・平均の負け・最悪を出す。同じ日に売った同じ銘柄の買付は、まとめて1件と数える。前日の終値で売りの条件に達していた売りを「条件どおり」、達していなかった売りを「条件に達する前の売り」として分ける。この数字だけで方法の良し悪しは決めない（方法は [plan-test](analysis/plan-test/README.md) で見る）

「−20% で売る」は、過去検証の損切りの試験で効果を示せていない。「−15% で見直す」は検証していない（[売りのルールの検証](analysis/exit-rules/README.md)）。報告の末尾に毎回そのことを書く。損失の上限として残すかどうかは利用者が決める。

毎日の自動実行（`scripts/daily_record.py`）は、`holdings.json` があれば最新の営業日の確認を1回だけ行います。失敗しても台帳の記録には影響せず、次の実行でやり直します。対応が必要なことと確認の失敗は、Mac の通知で知らせます（[設定](../scripts/launchd/README.md)）。銘柄ごとの損益率は配当を含まず、ETF との比較と売り終わった取引は含みます。

### 買う前の確認（precheck）

買う株数・想定の価格・いまの口座の現金を入れると、計算だけをして次を出します。保有の時価は最新の `holdings check` の終値を使い（その後に買った分は約定額）、API は呼びません。

- 買う額、残る現金、口座（現金＋保有の時価）に対する株全体・この銘柄・いちばん大きい銘柄の割合、買った後の銘柄数と株数
- この買いの損失（円と口座に対する％）：損切りの条件どおりに売れた場合と、翌朝の急落で −10%・−20%・−33% になった場合。保有する株がすべて同じ日に −10% になった場合も出す。損切りは監視リストの売りの条件（なければ `--stop-pct`、既定 −8%）。−10%・−33% は、過去検証（plan-test-v1）で損切りで売った取引の平均（−10.0%）と最悪（−32.6%）
- 注意：現金が足りない、銘柄数・株数の上限（監視リストの `rules`）を超える、この銘柄が口座の30%を超える（検証した上限ではない）、監視リストにない、監視リストで「買う条件を満たした」ではない

## 口座全体の成績（account）

月末ごろに1回、証券口座の総額（株の時価と現金の合計）と現金を、入金・出金があればその日と額を記録します。記録は `data/holdings/account.json`（個人の情報で、Git には入れない）に置きます。自動では取れないので、利用者が入れます。

```bash
python -m stockpilot account record --date 2026-12-30 --total 1050000 --cash 400000   # 月末の総額と現金
python -m stockpilot account flow --date 2027-01-10 --yen 100000 --note 追加入金      # 入金は正、出金は負
python -m stockpilot account report                                                  # 2回目の記録から成績を出す
python -m stockpilot account show
```

- **口座の収益**：記録と記録の間ごとに、入出金を除いた増え方（修正ディーツ法。入金はその日から数え、元手の増加を利益にしない）
- **ETF を持ち続けた場合**：最初の総額を、その日の終値で1306にすべて入れ、入金は1306を買い、出金は1306を売ったとする（入出金の日以降の最初の取引日の終値。分配金は現金で受け取る。費用・税は含めない）。最後の記録の日の差を円で出す。株の選び方と、現金で待った期間の両方を含んだ差になる
- **最大の下落**：期間の収益をつないだ値の、それまでの最高からの下落。月末の記録だけで測るので、月の途中で戻った下落は入らない
- 月ごとの成績は数銘柄の値動きで大きくぶれるので、数か月〜1年の月次成績では方法の良し悪しを決めない（方法は [plan-test](analysis/plan-test/README.md) で見る）
- 最初の記録以前の入出金は最初の総額に含まれるとして数えず、最後の記録より後の入出金は次の記録から数える。記録の日が休日なら、その前の取引日の終値を使う

## 監視リスト（watchlist）

買う候補を、買う条件・やめる条件・期限・買った後の売りの条件と一緒に前もって書いておき、毎日の `holdings check` で引けの値と照らします。買うかどうかを当日の値動きで決めないためのものです。記録は `data/holdings/watchlist.json`（個人の情報で、Git には入れない）に置きます。報告だけで、注文はしません。

```bash
python -m stockpilot watchlist add --code 5857 --name "ARE HD" --date 2026-12-10 \
  --reason "営業利益の進捗が前年より14pt高い" --break "業績予想の下方修正" \
  --above-sma 20 --cancel-below 3000 --until 2027-01-29 --max-loss-yen 4000 \
  --target-pct 10 --stop-pct -8 --max-sessions 20
python -m stockpilot watchlist remove --code 5857 --reason "下方修正"   # やめる理由は必須
python -m stockpilot watchlist show
```

- 買う条件（すべてを同じ日の終値で満たすとき）：`--buy-at-or-below`（この値以下）、`--buy-at-or-above`（この値以上）、`--above-sma`・`--below-sma`（N営業日平均より上・下。平均は分割調整後の値で計算）、`--not-before`（この日以降。決算の後に判断したいとき）。価格か平均の条件を1つ以上決める
- やめる条件：`--until`（期限。必須）と `--cancel-below`（この値を下回ったら）。該当すると報告で知らせ、`remove` で外す
- 買った後の売りの条件（`--target-pct`・`--stop-pct`・`--max-sessions`）は必須。買ったら `holdings add` に同じ値を入れる
- 買う株数は、1銘柄の上限（`rules.max_shares`、既定100株）で出す。`--max-loss-yen` を決めると、損切りで売った場合の損失がその額に収まる株数（単元未満株）と上限の少ない方を出す。どちらの場合も、損切りで売ったときの損失額を併記する
- 保有の上限（`rules.max_names`、既定5銘柄）に達している間は、条件を満たしても「枠が空いていないので買わない」と出す。監視は10銘柄まで（`rules.max_entries`）
- やめる理由（`--break`）を毎回出す。下方修正や材料の値動きなど、自動では判定できないので、買う条件を満たしたときは先に人が確かめる
- 監視中の銘柄の TDnet の開示と、次の決算の推定日も出す。決算が買った後の保有期間に入りそうなら知らせる

条件は利用者が決めたもので、検証していない（スイングの型・地合いの条件は過去検証で不採用）。報告の末尾に毎回そのことを書く。
