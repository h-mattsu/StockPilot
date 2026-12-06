# StockPilot

StockPilot は、国内株式（東証）のスイングと中期投資の判断を毎日作り、**その判断が本当に役に立つか**を実際の株価で確かめるための環境です。利用者が売買を決めるための案を出すところまでが範囲で、発注はしません。

> **はじめての方へ**：株の知識がなくても読めるように、何の情報を集めて、どう判断し、どう確かめているかを [StockPilot のしくみ](docs/guide.md) にまとめています。まずはこちらを読んでください。

## 全体像

```mermaid
flowchart LR
  subgraph IN["集める"]
    J["J-Quants<br/>株価・決算"]
    T["TDnet<br/>適時開示"]
    E["公式の予定表<br/>日銀・FOMC など"]
    W["ニュース"]
  end
  subgraph WORK["分析する"]
    P["Python<br/>数字を計算"]
    A["AI エージェント<br/>ニュースを読み判断"]
  end
  subgraph OUT["固定して確かめる"]
    L[("台帳<br/>records/")]
    S["答え合わせ<br/>5〜120営業日後"]
  end
  J --> P
  T --> P
  E --> P
  W --> A
  P --> A
  P --> L
  A --> L
  L --> S
```

- **Python** が J-Quants API V2 から判断時点までのデータを取り、指標・期待値・下振れを計算します。同じデータからは同じ数字が出ます。
- **AI エージェント**（Claude Code や Codex など、種類は問いません）が、保存された数字・予定・ニュースだけを読み、銘柄ごとの判断と予想を JSON に書きます。アプリはその JSON を検査して固定し、採点します。アプリの中からモデルを呼ぶことは前提にしていません。
- **台帳**は、コードとは別の記録用リポジトリ（`records/`）に固定し、あとから書き換えません。判断の翌営業日の始値で売買したとみなし、5・10・20・60・120営業日後に実績と照合します。比較相手は、同じ費用・条件での単純保有と TOPIX 連動 ETF（1306）です。

構成の詳細は [アーキテクチャ](docs/design/architecture.md)、処理の順序は [シーケンス](docs/design/sequence.md) を参照してください。

## 毎営業日の流れ

2026-12-01 から、実際の相場での検証（前向き検証）を毎営業日続けています。判断日は AI の知識の締切（2026-06）より後なので、AI が結果を覚えていることはありません。

| 時刻（JST） | すること | 担当 |
| --- | --- | --- |
| 17:30 | 判断の入力・近い予定・全銘柄の順位・スイングの型のシグナルを固定する | Mac の launchd（自動） |
| 続けて | ニュースを集め、銘柄ごとの判断を書き、検査に通れば4戦略の株数を固定する | Claude Code（自動、ヘッドレス） |
| 21:00・翌 8:00 | 失敗した分を再試行する。翌 9:00 を過ぎた日は作らない | 自動 |
| 週1回程度 | 満期が来た判断を採点する（`forward score` など） | 手動 |

台帳を書くのは自動実行だけです。人や対話中の AI は読むだけで、判断を手で直しません。登録方法は [日次記録の定期実行](scripts/launchd/README.md)、手順の詳細は [前向き検証](docs/forward/README.md) にあります。

| 台帳 | 記録する内容 | 比較相手 |
| --- | --- | --- |
| [日次の判断](docs/forward/README.md)（v1：100株単位、[v2](docs/forward-v2/README.md)：1株単位、12/4 から） | 入力・ニュース・AI の判断・4戦略の目標株数 | 単純保有・TOPIX 連動・定量のみ・AI 併用 |
| [スクリーニング順位](docs/screen-ledger/README.md) | 除外条件を通過した全銘柄（約700）の点数と順位 | 順位IC・5分位・上位20銘柄と全銘柄・TOPIX |
| [スイングの型](docs/swing-ledger/README.md) | 5つの型（v1 の A・B・C と v2 の A2・C2）のシグナル | TOPIX・無作為の対照 |
| [外部推奨](docs/picks/README.md) | 他の AI・記事などの推奨を少額で買ったと仮定した記録 | 同額の TOPIX 連動 |

ルールを変えるときは、採用の基準を結果を見る前に [journal.md](docs/forward/journal.md) に書き、変更前のルールと並べて採点します。v2 の採否と、1週間〜1か月の予想の精度は、2027年6月ごろに1回だけ判定します。

## これまでの検証結果

過去データの検証は、どれも条件を事前に固定してから実行しました。数字は売買費用を差し引いた後の値です。現時点で、TOPIX 連動を安定して上回るルールは見つかっていません。

- **[長期シミュレーション](docs/analysis/long-simulation/README.md)**：日立・三菱商事・三井不動産の約11か月では、TOPIX 連動が +29.8%、3銘柄の保有が +18.2%、定量ルールのスイングが −4.7% でした。スイングは116回の売買で初期資金の約3%を費用に払いました。
- **[候補スクリーニング](docs/analysis/candidate-screen/README.md)**：60営業日の平均では上位20銘柄が TOPIX を上回りましたが、上回った判断日は 25/51（49%）で、採用基準の6割に届きませんでした。いまは調べる候補の一覧としてだけ使います。
- **[スイングの型](docs/analysis/swing-setups/README.md)**：東証の全普通株の約3.3万トレードで、3つの型とも採用基準を満たしませんでした。最も良いブレイクアウトでも、TOPIX に対する超過は平均 −0.19% でした。
- **[需給と業績修正](docs/analysis/supply-demand/README.md)**：10年分・約1,500銘柄で調べた。空売りの大口報告が多い銘柄は、その後に下がる傾向が5年続けて出た（順位相関 +0.061、t 4.36）。ただし、買い候補を選ぶ基準は満たさなかったので、「避ける」条件として前向きに確かめる。業績予想の修正と信用買い残の増減は効かなかった。
- **[寄付前の取り消し（overnight_guard）](docs/analysis/overnight-guard/README.md)**：未使用期間で発動が0日だったため、評価できませんでした。

このほかの予測・照合の記録は [docs/analysis/](docs/analysis/) にあります。

## はじめかた

1. Docker（OrbStack など）と VS Code の Dev Containers 拡張機能を用意し、リポジトリを **Reopen in Container** で開きます。
2. `cp -n .env.example .env` で `.env` を作り、`JQUANTS_API_KEY` を設定します。
3. テストを実行します：`python -m unittest discover -s tests`
4. 試しに候補を出します：`python -m stockpilot screen --date 2026-12-04 --max-lot-yen 900000`

詳しい手順は [開発環境と準備](docs/setup.md)、すべてのコマンドは [コマンドと機能の詳細](docs/commands.md) にあります。

## 文書の地図

| 知りたいこと | 文書 |
| --- | --- |
| 何をしているシステムか（初心者向け） | [StockPilot のしくみ](docs/guide.md) |
| 構成要素・データの置き場所・役割分担 | [アーキテクチャ](docs/design/architecture.md) |
| 毎日の処理・採点・照会の順序 | [シーケンス](docs/design/sequence.md) |
| ニュースの集め方と、巡回を保留している理由 | [ニュース収集の設計](docs/design/news-collection.md) |
| 判断日時を指定した材料の取得 | [判断日時を指定した取得](docs/design/as-of-analysis.md) |
| 各コマンドの使い方とルール | [コマンドと機能の詳細](docs/commands.md) |
| 開発環境・API キー・会話履歴の保存 | [開発環境と準備](docs/setup.md) |
| 日々の台帳と採否の基準 | [前向き検証](docs/forward/README.md)・[journal.md](docs/forward/journal.md) |
| 過去データでの検証結果 | [docs/analysis/](docs/analysis/) |
| AI エージェントの作業方針 | [AGENTS.md](AGENTS.md) |

## 未実装・今後の課題

- [ ] 判断時に集めたニュース（`news.json`）が数週間たまったら、判断が変わったか・取りこぼしがあったかを見て、巡回による自動収集が要るかを決める。[ニュース収集の設計](docs/design/news-collection.md)
- [ ] 独立報道と国内の業種別情報を `evidence` に追加する。[中期分析の材料と課題](docs/analysis/company-research.md)
- [ ] スクリーニング台帳を、60営業日で120日分たまった時点（2027年夏ごろ）に事前の基準で評価する。
- [ ] 記録用リポジトリ（`records/`）の置き場所を決める。今は Mac の中にしかなく、外部への控えがない。

必要になったら足すもの：
- **アプリから直接モデルを呼ぶ経路**（`analyze` と、`--assessment` なしの `review`・`decision`）：呼びたい提供元が出てきたら、その提供元のアダプターを1つ足します。今あるのは OpenAI 用だけで、実キーでは未確認です。
- **Web API とスマホからの照会**：外出先からは Claude Code の Remote Control で台帳を読めば足ります。ほかの仕組みから呼ぶ必要が出たら作ります。
- **PostgreSQL への保存**：記録の量が増えたり、日をまたいだ検索が必要になったら、用意済みの DB コンテナを JSONB で使います。

予測精度を上げるための検証案は [今後の課題](docs/analysis/future-work.md) と [中期予測の検証順](docs/analysis/medium-term-backlog.md) にまとめています。

## AI で作業する

分析・実装の方針は AI の種類によらず共通で、[AGENTS.md](AGENTS.md) にあります。スキルは Codex 用が `.agents/skills/`、Claude Code 用が `.claude/skills/` にあり、同じ内容に揃えます。

| スキル | 使う場面 |
| --- | --- |
| stockpilot-requirements | 投資目的・制約・判断基準・実装範囲を整理し、それに沿って実装する |
| stockpilot-forecast-review | 予測・売買判断・バックテストの定性判断を作り、実績と照合する |

過去の日付で予測を作る場合は、モデルの学習データに実績が含まれている可能性があります。forecast-review スキルの「事後情報の混入を防ぐ」に従ってください。
