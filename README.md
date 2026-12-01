# StockPilot

StockPilot の初版は国内株式を対象とします。東証プライムの候補探索と、指定銘柄の日足を使った分析を Python 3.12 の CLI から実行できます。日報の保存先として PostgreSQL 17 を用意しています。

Codex などの AI が銘柄を分析するための環境です。アプリが材料を取得して指標を計算し、AI が予測・保留の理由を記録します。実績判明後は [株価予測のスキル](.agents/skills/stockpilot-forecast-review/SKILL.md) に沿って答え合わせを行います。

## 初版の実装内容

| 利用場面 | 実装予定の動作 |
| --- | --- |
| 市場終了後に候補を探す | 対象市場の銘柄一覧と概況から候補を抽出する。初回は空の監視リストから開始し、次回以降は既存の監視銘柄も再評価する。 |
| 日報で判断理由を確認する | Python が指標を計算し、AI が根拠と反対材料を評価する。不足材料を追加取得して再分析し、日報・参照データ・監視リストの変更理由を PostgreSQL に保存する。 |
| 指定銘柄について質問する | Web API で市場・銘柄・質問を受け付け、日報作成と共通の分析処理を呼ぶ。分析 ID で結果と根拠を照会する。 |
| 外出先で過去の日報を読む | スマホの Codex Remote から保存済みの日報を照会し、作成時の基準時点と数値を確認する。 |

[シーケンス図](docs/design/sequence.md) に初版の処理順と受け入れ例を示します。[全体構成図（draw.io）](docs/design/architecture.drawio) の個別通知は将来の拡張案です。

## 国内株分析の準備

1. リポジトリ直下に `.env` がない場合は `cp -n .env.example .env` で作成します。市場スキャンには `JQUANTS_API_KEY`、AI による個別分析には追加で `OPENAI_API_KEY` を設定します。
2. Dev Container の作成時に、Compose が `.env` を `app` の環境変数に読み込みます（Docker Compose 2.24 以降）。既存のコンテナで試す場合や起動中にキーを変更した場合は、リポジトリ直下の Bash で次を実行すると、そのターミナルで使えます。 [Docker Compose の環境変数設定](https://docs.docker.com/compose/how-tos/environment-variables/set-environment-variables/#use-the-env_file-attribute)

```bash
set -a
source .env
set +a
```

## 市場スキャン

初版は東証プライムの国内普通株を対象に、J-Quants API V2 の取引カレンダー・銘柄一覧・日足を使います。大引けは 15:30、日足の配信目安は 16:30 頃です。StockPilot は配信の余裕をみて 17:00 JST から当日分を確認します。休場日はスキップし、当日分が空なら取得待ちとして返します。同日の日足を取得するには Light 以上が必要です。Free では提供範囲内の過去日を指定して試せます。 [東証の立会時間](https://www.jpx.co.jp/equities/trading/domestic/01.html) · [J-Quants の更新タイミング](https://jpx-jquants.com/en/spec/data-update) · [プラン別の取得範囲](https://jpx-jquants.com/ja/spec/data-spec)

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
```

2026-12-01 からは、全銘柄の順位を毎営業日 `screen-ledger record` で固定し、`screen-ledger score` で実績と照合しています。手順と判定基準は [スクリーニング順位の前向き台帳](docs/screen-ledger/README.md) を参照してください。

## 候補銘柄の材料を取得

`research` は取引日のスキャン結果から候補を選び、次の材料を JSON で返します。OpenAI のキーは不要です。

```bash
python -m stockpilot research --date 2026-08-03 --code 3176
```

- **財務情報**　直近30暦日の財務サマリーから開示番号、公表日時、対象期間、実績・会社予想を取得します。同じ事業年度・連結区分・指標について、直前に公表された予想と比較します。
- **同業・市場比較**　スキャンで取得済みの日足と33業種コードを使い、対象銘柄を除く同業および東証プライムの国内普通株の等ウェイト平均と比較します。
- **株価・出来高**　直近5営業日の騰落率と、当日の出来高が前20営業日の平均の何倍かを計算します。必要な値が欠ける場合は結果を `null` にします。

`--code` を省くと追加候補すべてを対象にします。API の利用上限に達した場合は待機して再試行し、取得できない項目は銘柄ごとに理由を返します。Free では取得範囲に収まる過去の取引日を指定してください。

財務サマリーの夜間反映を見込み、翌暦日の 01:00 JST を分析の基準とし、対象の取引日までに公表された情報を取り込みます。JSON には基準時刻と取得を始めた時刻を含めます。過去の配信時刻や上書き前の開示内容は再現できないため、過去分には目安として記録します。 [J-Quants の財務仕様](https://jpx-jquants.com/ja/spec/fin-summary) · [データ更新の案内](https://jpx-jquants.com/ja/help/data)

## 個別銘柄の分析

分析コマンドは J-Quants の日足と OpenAI の Responses API を使います。OpenAI API キーを発行し、ルートの `.env` に `OPENAI_API_KEY` として保存します。既定モデルは `gpt-5-mini` で、`STOCKPILOT_OPENAI_MODEL` で Structured Outputs 対応モデルに変更できます。 [OpenAI API のクイックスタート](https://developers.openai.com/api/docs/quickstart) · [Structured Outputs](https://developers.openai.com/api/docs/guides/structured-outputs)

```bash
python -m stockpilot analyze 7203 --date 2026-08-03 --question '値動きと売買代金から、どこに注目すべき？'
```

Python が分析の基準日と数値を揃え、モデルが注目点・反対材料・追加取得の要否を返します。追加取得は同じ銘柄の過去 30 日または 90 日の日足に限り、取得済み期間を除きます。日足から比較用の平均売買代金を計算し、再分析に渡します。日付を指定する場合は J-Quants の契約範囲内の取引日を選んでください。

結果の JSON には判定、理由、参照した数値と対象期間、追加取得履歴が入ります。Python は根拠 ID が実際の入力に含まれることを検証し、表示する数値は取得・計算済みデータから組み立てます。追加取得 2 回または分析開始から 60 秒の上限、材料不足、応答の検証失敗などでは `hold` と理由を返します。

## 実装 TODO

**中期分析の優先順**

イベント起点の候補探索、東証・EDINET・業種別政策の都度取得、根拠付き中期評価の実行例は[国内株の中期分析で使える材料と残る課題](docs/analysis/company-research.md)にまとめています。 企業の補足資料や業界指標を追加し、保有中に再取得・比較する場合は [資料の更新手順](docs/analysis/company-research.md#資料を再取得して保有中の判断を更新する) を参照してください。

[判断日時を指定した株価・開示・ニュースの取得設計](docs/design/as-of-analysis.md)

```bash
python -m stockpilot evidence --code 8306 --as-of 2025-05-01T23:59:00+09:00 > evidence.json
```

- [x] 任意の国内銘柄について、判断日時までの日足・直近の決算と修正・過去30暦日の日銀金融政策決定文を手動取得する。JSONに出典と欠損理由を含める。終了コード1でも部分取得したJSONを読める。OpenAI APIキーは不要。
- [ ] 独立報道と国内の業種別情報を追加し、既存の業種別政策の入力と比較する。
- [ ] 未使用の過去期間で上の手順を通し、予測を保存してから実績と照合する。特に「上昇と予測し、実際は5%以上下落した件数」と、実際の上昇を拾えた件数を確認する。[中期予測の検証順](docs/analysis/medium-term-backlog.md)
- [ ] 分析から答え合わせまで実行できた段階で、ニュースを定期収集するか判断する。判断材料は、都度取得で欠けた情報、後日復元できなかった記事の版、必要な取得頻度とする。[ニュース収集の設計案](docs/design/news-collection.md)

**実装状況とその他の課題**

- [x] 初版の市場・データ提供元を選び、取引日、終値の取得可能時刻、候補の抽出条件・件数、監視の追加・継続・解除条件を決める。
- [x] 市場データの取得と候補抽出を CLI で実装する。候補ゼロと取得失敗を区別し、既存銘柄との重複を除く。
- [x] J-Quants API キーを使い、CLI を提供範囲内の取引日で実行して実データを確認する。
- [x] 個別銘柄分析を CLI で実装する。AI の追加取得依頼と根拠を検証し、回数・時間の上限または材料不足で終了した銘柄に保留理由を残す。
- [x] 候補銘柄の財務サマリー、同業・市場との騰落率比較、出来高倍率を取得する CLI を用意する。
- [ ] OpenAI API キーを使い、CLI で実モデルの応答を確認する。
- [ ] PostgreSQL に分析入力・日報・監視リストの変更を保存する。テスト銘柄で初回の追加、翌取引日の見直し、欠損時の継続を確認する。
- [ ] 日報作成・照会の CLI と定期実行を用意する。cron 相当の仕組みや Jenkins からの起動方式を選び、同じ取引日を再実行しても変更履歴が重複しないことを確認する。
- [ ] Web API に銘柄分析の受付と結果照会を実装する。案は `POST /analyses` と `GET /analyses/{id}`。質問に対する回答から参照した数値と基準時点をたどれることを確認する。
- [ ] Mac とコンテナが稼働した状態でスマホをペアリングし、Remote の回答を保存済み日報と照合する。

## 市場設定と今後の拡張

日足と売買代金は市場の現地通貨で扱います。日本向けの通貨・タイムゾーン・日足取得開始時刻・監視のしきい値を [市場設定](stockpilot/market.py) にまとめ、スキャンと個別分析に渡します。J-Quants 固有の銘柄コード・市場区分・レスポンス形式は [取得処理](stockpilot/jquants.py) で変換します。モデルの呼び出しは `StockAnalyzer` を介して差し替えられます。

海外株式は今後の課題です。追加時は対象市場のデータ取得元と取引カレンダーを選び、取引セッション（短縮取引を含む）、日足の配信時刻、現地通貨での売買代金の定義としきい値を確認します。

## Codex で要件を整理する

このリポジトリには、設計前の要件整理に使う [stockpilot-requirements](.agents/skills/stockpilot-requirements/SKILL.md) を用意しています。Codex の入力欄で次のように呼び出せます。

```text
$stockpilot-requirements 候補を探して日報を読めるようになるまでの流れに沿って、初版で決めるべき要件を整理してください。
```

プロジェクト用スキルの配置と呼び出し方は、[Codex のスキルガイド](https://developers.openai.com/codex/skills)を参照してください。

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

## 新規・保有の判断と資産配分

`evidence` で材料を揃え、`decision` で新規購入と保有を評価し、`portfolio` で現金・費用・下振れを含めた日次の候補を比較します。[実行方法・検証結果](docs/analysis/portfolio-validation/README.md)

## スイング・中期の日次バックテスト

1営業日1回の判断を想定しています。定量値を `quantify` で再現し、AIの定性評価と統合します。設定で、予想PER・PBR・配当利回り・決算進捗率・次の決算日と権利落ち日の推定を入力に加え、配当込みで成績を照合できます。`evidence` も同じ材料を出力します。需給（信用残・空売り・投資部門別。J-Quants Standard 以上）と、判断から約定までの米国市場の動き（寄付前に新規購入を取り消す任意の設定を含む）も加えられます。`backtest` は次の取引日始値で売買を模擬し、5・10・20・60・120営業日の個別予測と、日次運用の実績を照合します。[実行方法・検証結果](docs/analysis/daily-backtest/README.md)

## スイングの型の過去検証

`swing` は、ブレイクアウト・押し目・ギャップアップの3つの型を、仕掛け・損切り・手仕舞いまで機械的に定義したものです。東証の全普通株で、2022-09〜2026-11 のトレードを模擬します（逆指値のギャップ約定・ストップ高安・費用を含む）。3つとも事前に決めた採用基準を満たしませんでした。[事前条件と結果](docs/analysis/swing-setups/README.md)
