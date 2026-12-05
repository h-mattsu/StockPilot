# StockPilot

StockPilot は、国内株式（東証）のスイングと中期投資の判断を作り、その判断が実際に役立つかを検証するための環境です。1営業日に1回、判断した時点までのデータだけを使います。

- **Python** が J-Quants API V2 から時点付きのデータを取得し、指標・金額・順位を計算します。定量値はプログラムで再現できる形で保存します。
- **AI エージェント**（Claude Code や Codex など、種類は問いません）が、台帳に保存した入力だけを読んで定性材料を解釈し、判断と予想騰落率を JSON に書きます。材料の整理や台帳の手入れもエージェントの役割です。アプリはその JSON を検証して固定し、採点します。アプリの中でモデルを呼ぶことは前提にしていません。
- 判断はコードとは別の記録用リポジトリ（`records/`）の台帳に固定し、あとから書き換えません。翌営業日の始値で約定したとみなし、5・10・20・60・120営業日後に実績と照合します。比較相手は、同じ費用・条件での単純保有と TOPIX 連動 ETF（1306）です。

> **はじめての方へ**：株の知識がなくても読めるように、何の情報を集めて、どう判断し、どう確かめているかを [StockPilot のしくみ](docs/guide.md) にまとめています。まずはこちらを読んでください。

利用者が売買するための案を出すところまでが範囲で、発注はしません。全体の流れは [シーケンス](docs/design/sequence.md)、作業方針は [AGENTS.md](AGENTS.md) を参照してください。

## 毎営業日の流れ

2026-12-01 から、実際の相場での前向き検証を毎営業日続けています。判断日はモデルの知識の締切（2026-06）より後なので、記憶による事後情報は混ざりません。

| 時刻（JST） | 処理 | 実行 | 出力 |
| --- | --- | --- | --- |
| 17:30（21:00・翌 8:00 に再試行） | `forward prepare`：判断の入力を固定 | Mac の launchd（自動） | `docs/forward/ledger/<日付>/input.json` |
| 同上 | `screen-ledger record` → `verify`：全銘柄のスクリーニング順位を固定 | 同上 | `records/screen-ledger/<日付>.json` |
| 同上 | `forward context`：近く予定された市場全体の出来事と推定決算日を固定 | 同上 | `docs/forward/ledger/<日付>/context.json` |
| 同上 | `swing-ledger record`：スイングの型のシグナルを固定 | 同上 | `records/swing-ledger/<日付>.json` |
| 記録に続けて | 社会・業種・銘柄のニュースを集め、出典と時刻付きで固定する | Claude Code（自動、ヘッドレス） | `docs/forward/ledger/<日付>/news.json` |
| 同上 | 入力・予定・ニュースだけを読み、銘柄ごとの判断・理由・根拠ID・予想騰落率を書く | 同上 | `docs/forward/ledger/<日付>/ai.json` |
| 同上 | `forward commit`：検査して4戦略の目標株数を固定 | 自動（失敗時は 21:00 に再試行か手動） | `docs/forward/ledger/<日付>/decision.json` |
| 随時（週1回程度） | `forward score`・`screen-ledger score`・`swing-ledger score`・`python -m stockpilot.picks score` | 手動 | 各フォルダの `scorecard.json` |

台帳と採点は、コードのリポジトリではなく記録用のリポジトリ `records/`（コードの側では無視）に保存します。`docs/forward/ledger` などはそこへのシンボリックリンクです。launchd は書いたファイルだけを `records/` にコミットし、リモートがあればプッシュします。コードのリポジトリには日次のコミットを作りません。登録方法は [日次記録の定期実行](scripts/launchd/README.md) を参照してください。

前向き検証の台帳は4つあります。

| 台帳 | 記録する内容 | 比較相手 |
| --- | --- | --- |
| [日次の判断](docs/forward/README.md)（v1：100株単位、[v2](docs/forward-v2/README.md)：1株単位、12/4 から） | 入力・AI の判断・4戦略の目標株数 | 単純保有・TOPIX 連動・定量のみ・AI 併用 |
| [スクリーニング順位](docs/screen-ledger/README.md) | 除外条件を通過した全銘柄（約700）の点数と順位 | 順位IC・5分位・上位20銘柄と全銘柄・TOPIX |
| [スイングの型](docs/swing-ledger/README.md) | 5つの型（v1 の A・B・C と v2 の A2・C2）のシグナル | TOPIX・無作為の対照 |
| [外部推奨](docs/picks/README.md) | 他の AI・記事などの推奨を少額で買ったと仮定した記録 | 同額の TOPIX 連動 |

ルールを変えるときは、採用基準を結果を見る前に [journal.md](docs/forward/journal.md) に書き、変更前のルールと並べて採点します。v2 の採否の基準（2027年6月ごろに判定）も journal に固定しています。台帳の判断は自動実行だけが書きます。

## これまでの検証結果

過去データの検証は、どれも条件を事前に固定してから実行しました。数字は売買費用を差し引いた後の値です。現時点で、TOPIX 連動を安定して上回るルールは見つかっていません。

- **[長期シミュレーション](docs/analysis/long-simulation/README.md)**：日立・三菱商事・三井不動産の約11か月では、TOPIX 連動が +29.8%、3銘柄の保有が +18.2%、定量ルールのスイングが −4.7% でした。スイングは116回の売買で初期資金の約3%を費用に払いました。
- **[候補スクリーニング](docs/analysis/candidate-screen/README.md)**：60営業日の平均では上位20銘柄が TOPIX を上回りましたが、上回った判断日は 25/51（49%）で、採用基準の6割に届きませんでした。いまは調べる候補の一覧としてだけ使います。
- **[スイングの型](docs/analysis/swing-setups/README.md)**：東証の全普通株の約3.3万トレードで、3つの型とも採用基準を満たしませんでした。最も良いブレイクアウトでも、TOPIX に対する超過は平均 −0.19% でした。
- **[寄付前の取り消し（overnight_guard）](docs/analysis/overnight-guard/README.md)**：未使用期間で発動が0日だったため、評価できませんでした。

このほかの予測・照合の記録は [docs/analysis/](docs/analysis/) にあります。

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
| | `analyze` | アプリからモデル API を呼んで1銘柄を分析する（任意。現在は OpenAI 用、実キーでは未確認） |
| 過去で検証する | `backtest-inputs`・`backtest` | 固定した入力と AI 判断で日次売買を再生する |
| | `backtest-diagnostics freeze｜score` | 5営業日の比較を固定・採点する |
| | `screen-backtest` | 候補スクリーニングを過去の日付で再生する |
| | `swing fetch｜run` | スイングの型を全銘柄で再生する |

テストは `python -m unittest discover -s tests` で実行します。

## 国内株分析の準備

1. リポジトリ直下に `.env` がない場合は `cp -n .env.example .env` で作成し、`JQUANTS_API_KEY` を設定します。アプリからモデル API を直接呼ぶ場合はその提供元のキー（現在の実装では `OPENAI_API_KEY`）、判断時点のドル円・米国金利を取得する場合は `FRED_API_KEY` も設定します。
2. Dev Container の作成時に、Compose が `.env` を `app` の環境変数に読み込みます（Docker Compose 2.24 以降）。既存のコンテナで試す場合や起動中にキーを変更した場合は、リポジトリ直下の Bash で次を実行すると、そのターミナルで使えます。 [Docker Compose の環境変数設定](https://docs.docker.com/compose/how-tos/environment-variables/set-environment-variables/#use-the-env_file-attribute)

```bash
set -a
source .env
set +a
```

J-Quants は Light プランで、2021-12-01 以降の日足を当日分まで取得できます。Claude Code からは [.mcp.json](.mcp.json) の J-Quants MCP サーバーでもデータを参照できます。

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

`screen` は東証プライム全体から、1単元（100株）が予算内に収まる銘柄を4指標（モメンタム・予想修正・割安・収益性）の等ウェイト順位で並べ、上位20銘柄を返します。過去検証では採用基準を満たさなかったため、調べる候補の一覧として使います。詳細と検証結果は [候補スクリーニング](docs/analysis/candidate-screen/README.md) を参照してください。

```bash
python -m stockpilot screen --date 2026-12-01 --max-lot-yen 900000
# スタンダードも含めて順位をつけ、指定銘柄の順位か除外理由を requested に出す
python -m stockpilot screen --date 2026-12-01 --market prime --market standard --min-turnover-yen 0 --code 1662
```

`--market` を付けない場合の対象は東証プライムだけです。スタンダードを含めた順位は銘柄を比べる参考で、予測力は検証していません。

2026-12-01 からは、全銘柄の順位を毎営業日 `screen-ledger record` で固定し、`screen-ledger score` で実績と照合しています。手順と判定基準は [スクリーニング順位の前向き台帳](docs/screen-ledger/README.md) を参照してください。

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

任意の銘柄について判断日時を指定する場合は `evidence` を使います。判断日時までの日足・直近の決算と修正・過去30暦日の日銀金融政策決定文を、出典と欠損理由付きで返します。終了コード1でも、部分的に取得した JSON を読めます。設計は [判断日時を指定した取得](docs/design/as-of-analysis.md) を参照してください。

```bash
python -m stockpilot evidence --code 8306 --as-of 2025-05-01T23:59:00+09:00 > evidence.json
```

## アプリから直接モデルを呼ぶ分析（任意、未確認）

日々の分析は、AI エージェントが保存済みの入力を読んで JSON に書く方法で行っており、この経路は使っていません。実キーでの応答も確認していません。モデルの呼び出しは `structured(content, instructions, schema, name, token_limit, timeout)` を持つアダプターで差し替える構成で、現在あるのは OpenAI 用（[openai_analyzer.py](stockpilot/openai_analyzer.py)）だけです。

現在のアダプターは J-Quants の日足と OpenAI の Responses API を使います。OpenAI API キーを発行し、ルートの `.env` に `OPENAI_API_KEY` として保存します。既定モデルは `gpt-5-mini` で、`STOCKPILOT_OPENAI_MODEL` で Structured Outputs 対応モデルに変更できます。 [OpenAI API のクイックスタート](https://developers.openai.com/api/docs/quickstart) · [Structured Outputs](https://developers.openai.com/api/docs/guides/structured-outputs)

```bash
python -m stockpilot analyze 7203 --date 2026-08-03 --question '値動きと売買代金から、どこに注目すべき？'
```

Python が分析の基準日と数値を揃え、モデルが注目点・反対材料・追加取得の要否を返します。追加取得は同じ銘柄の過去 30 日または 90 日の日足に限り、取得済み期間を除きます。日足から比較用の平均売買代金を計算し、再分析に渡します。日付を指定する場合は J-Quants の契約範囲内の取引日を選んでください。

結果の JSON には判定、理由、参照した数値と対象期間、追加取得履歴が入ります。Python は根拠 ID が実際の入力に含まれることを検証し、表示する数値は取得・計算済みデータから組み立てます。追加取得 2 回または分析開始から 60 秒の上限、材料不足、応答の検証失敗などでは `hold` と理由を返します。


## 新規・保有の判断と資産配分

`evidence` で材料を揃え、`decision` で新規購入と保有を評価し、`portfolio` で現金・費用・下振れを含めた日次の候補を比較します。AI の判断 JSON は `--assessment` で検証します。[実行方法・検証結果](docs/analysis/portfolio-validation/README.md)

## スイング・中期の日次バックテスト

1営業日1回の判断を想定しています。定量値を `quantify` で再現し、AIの定性評価と統合します。設定で、予想PER・PBR・配当利回り・決算進捗率・次の決算日と権利落ち日の推定を入力に加え、配当込みで成績を照合できます。`evidence` も同じ材料を出力します。需給（信用残・空売り・投資部門別）と、判断から約定までの米国市場の動き（寄付前に新規購入を取り消す任意の設定を含む）も加えられます。`backtest` は次の取引日始値で売買を模擬し、5・10・20・60・120営業日の個別予測と、日次運用の実績を照合します。[実行方法・検証結果](docs/analysis/daily-backtest/README.md)

## スイングの型の検証

ブレイクアウト・上昇トレンドの押し目・ギャップアップの継続という3つの型を、仕掛け・損切り・手仕舞い・保有上限まで機械的に定義しました。東証の全普通株で 2022-09〜2026-11 のトレードを模擬し（逆指値のギャップ約定・ストップ高安・費用を含む）、3つとも事前に決めた採用基準を満たしませんでした。[事前条件と結果](docs/analysis/swing-setups/README.md)

```bash
python -m stockpilot swing fetch   # 全銘柄の日足を data/swing/ に保存（git 外、約35分、1回だけ）
python -m stockpilot swing run     # results.json と trades.csv を出力
```

2026-12-01 からは、v1 の3つの型と、改良案の A2（TOPIX が SMA200 より上のときだけ）・C2（損切りを 2×ATR20 に変更）のシグナルを [スイングの前向き台帳](docs/swing-ledger/README.md) に毎営業日記録しています。改良案は過去の結果を見て考えたものなので、前向きのデータだけで判定します。[v2 の事前条件](docs/analysis/swing-setups/protocol-v2.md)

## 未実装・今後の課題

初期設計では、日報を PostgreSQL に保存し、Web API やスマホから照会する構成を想定していました（[シーケンス](docs/design/sequence.md)・[全体構成図](docs/design/architecture.drawio)）。実際の記録は記録用リポジトリ（`records/`）の JSON 台帳で行っており、次の項目は未着手です。

- [ ] PostgreSQL に分析入力・日報・監視リストの変更を保存する。DB コンテナは用意済みです。
- [ ] 独立報道と国内の業種別情報を `evidence` に追加する。[中期分析の材料と課題](docs/analysis/company-research.md)
- [ ] 判断時に集めたニュース（`news.json`）が数週間たまったら、判断が変わったか・取りこぼしがあったかを見て、巡回による自動収集が要るかを決める。[ニュース収集の設計](docs/design/news-collection.md)
- [ ] スクリーニング台帳を、60営業日で120日分たまった時点（2027年夏ごろ）に事前の基準で評価する。

アプリから直接モデルを呼ぶ経路（`analyze` と、`--assessment` なしの `review`・`decision`）は、課題ではなく必要時に足すものとして扱います。アプリから呼びたい提供元が出てきたときに、その提供元のアダプター（`structured(...)` を持つクラス）を1つ追加し、実キーで応答を確認します。判断・検証の側は変えません。現在あるのは OpenAI 用だけで、実キーでは未確認です。

Web API とスマホからの照会も後回しにします。外出先からは Claude Code の Remote Control で作業中のセッションにつなぎ、台帳の JSON をそのまま読めば足ります。Web API（案：`POST /analyses` と `GET /analyses/{id}`）は、ほかの仕組みから呼ぶ必要が出たときに作ります。

予測精度を上げるための検証案は [今後の課題](docs/analysis/future-work.md) と [中期予測の検証順](docs/analysis/medium-term-backlog.md) にまとめています。

## AI で作業する

分析・実装の方針は AI の種類によらず共通で、[AGENTS.md](AGENTS.md) にあります。スキルは Codex 用が `.agents/skills/`、Claude Code 用が `.claude/skills/` にあり、同じ内容に揃えます。

| スキル | 使う場面 |
| --- | --- |
| stockpilot-requirements | 投資目的・制約・判断基準・実装範囲を整理し、それに沿って実装する |
| stockpilot-forecast-review | 予測・売買判断・バックテストの定性判断を作り、実績と照合する |

過去の日付で予測を作る場合は、モデルの学習データに実績が含まれている可能性があります。forecast-review スキルの「事後情報の混入を防ぐ」に従ってください。

## 開発環境の起動

1. Docker（OrbStack や Docker Desktop）を起動し、VS Code に Dev Containers 拡張機能をインストールします。
2. リポジトリを VS Code で開き、コマンドパレットから **Dev Containers: Reopen in Container** を実行します。
3. コンテナ内のターミナルで、Python からデータベースに接続できることを確認します。

```bash
/opt/venv/bin/python - <<'PY'
import os

import psycopg

with psycopg.connect(os.environ["DATABASE_URL"], connect_timeout=5) as conn:
    database, version = conn.execute(
        "SELECT current_database(), current_setting('server_version')"
    ).fetchone()
    print(f"Connected to {database} (PostgreSQL {version})")
PY
```

PostgreSQL は Compose 内の `db:5432` で利用でき、データは Docker の名前付きボリュームに保存されます。接続情報はローカル開発用です。

Python の依存パッケージを `requirements.txt` で変更した場合は、**Dev Containers: Rebuild Container** を実行します。

### Codex の会話履歴を Mac に残す

Mac から Dev Container を起動すると、会話ファイルは Mac の `~/.codex/sessions` に、アーカイブした会話は `~/.codex/archived_sessions` に保存されます。再構築後も同じフォルダを使います。コンテナ側の設定、ログイン情報、履歴のインデックスは Docker ボリューム `codex-data` に保存します。

**すでにこのコンテナで Codex を使っている場合**は、初回の再構築前に会話を Mac へコピーします。Codex の応答が終わったら、Mac 側のターミナルでリポジトリのルートから次を実行してください。

```bash
(
  set -euo pipefail
  umask 077
  cid=$(docker ps -q --filter "label=devcontainer.local_folder=$(pwd -P)" --filter "label=com.docker.compose.service=app")
  test -n "$cid" || { echo "StockPilot の Dev Container を起動してください" >&2; exit 1; }
  for folder in sessions archived_sessions; do
    if docker exec "$cid" test -d "/home/vscode/.codex/$folder"; then
      mkdir -p "$HOME/.codex/$folder"
      docker cp "$cid:/home/vscode/.codex/$folder/." - | tar -xkf - -C "$HOME/.codex/$folder"
    fi
  done
)
```

コピー後、VS Code で **Dev Containers: Rebuild Container** を実行します。初回は Codex に再ログインを求められる場合があります。

### Claude Code の会話履歴を Mac に残す

Claude Code の拡張機能はコンテナ作成時に入ります。このリポジトリの会話ファイルは Mac の `~/.claude/projects/-workspaces-StockPilot` に保存されます。他のプロジェクトの会話はコンテナから見えません。ログイン情報と設定（`CLAUDE_CONFIG_DIR=/home/vscode/.claude`）は Docker ボリューム `claude-data` に保存し、再構築後も保持します。

Claude Code の設定とスキルは [CLAUDE.md](CLAUDE.md) と `.claude/skills/` にあります。

**この設定を入れる前からコンテナで Claude Code を使っている場合**は、初回の再構築前に会話を Mac へコピーします。Claude の応答が終わったら、Mac 側のターミナルでリポジトリのルートから次を実行してください。

```bash
(
  set -euo pipefail
  umask 077
  cid=$(docker ps -q --filter "label=devcontainer.local_folder=$(pwd -P)" --filter "label=com.docker.compose.service=app")
  test -n "$cid" || { echo "StockPilot の Dev Container を起動してください" >&2; exit 1; }
  folder=.claude/projects/-workspaces-StockPilot
  mkdir -p "$HOME/$folder"
  docker cp "$cid:/home/vscode/$folder/." - | tar -xkf - -C "$HOME/$folder"
)
```

再構築後は Claude Code に一度ログインし直します。過去の会話は Claude Code の会話履歴（ターミナルでは `claude --resume`）から再開できます。

## コンテナ内で Docker を使う

Dev Container をリビルドすると、Docker CLI と Compose が利用できます。DooD（Docker-outside-of-Docker）構成なので、コンテナ内の Docker コマンドは OrbStack などホスト側の Docker エンジンに対して実行されます。

```bash
docker version
docker compose version
```


## 市場設定と今後の拡張

日足と売買代金は市場の現地通貨で扱います。日本向けの通貨・タイムゾーン・日足取得開始時刻・監視のしきい値を [市場設定](stockpilot/market.py) にまとめ、スキャンと個別分析に渡します。J-Quants 固有の銘柄コード・市場区分・レスポンス形式は [取得処理](stockpilot/jquants.py) で変換します。モデルの呼び出しは `StockAnalyzer` を介して差し替えられます。

海外株式は今後の課題です。追加時は対象市場のデータ取得元と取引カレンダーを選び、取引セッション（短縮取引を含む）、日足の配信時刻、現地通貨での売買代金の定義としきい値を確認します。
