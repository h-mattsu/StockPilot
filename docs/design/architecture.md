# アーキテクチャ

StockPilot の構成要素、データの置き場所、役割の分担をまとめる。毎日の処理の順序は [シーケンス](sequence.md)、株の知識がなくても読める説明は [StockPilot のしくみ](../guide.md) にある。

## 全体の構成

```mermaid
flowchart LR
  subgraph EXT["外部のデータ"]
    JQ["J-Quants API V2<br/>株価・財務・取引カレンダー"]
    TD["TDnet<br/>適時開示の見出し"]
    OFF["公式の予定表<br/>日銀・FRB・米労働省・総務省"]
    WEB["報道・公式発表<br/>（Web 検索）"]
  end

  subgraph MAC["利用者の Mac"]
    LD["launchd<br/>平日 8:00・17:30・21:00"]
    subgraph DC["Dev Container（app）"]
      DR["scripts/daily_record.py<br/>日次記録の司令塔"]
      PY["stockpilot（Python）<br/>取得・計算・検査・採点"]
      AG["Claude Code（ヘッドレス）<br/>ニュース収集と AI 判断"]
    end
    CODE[("コードのリポジトリ<br/>StockPilot")]
    REC[("記録のリポジトリ<br/>records/")]
  end

  USER(["利用者"])
  CHAT["対話中の AI エージェント<br/>Claude Code・Codex"]

  LD --> DR
  DR --> PY
  DR --> AG
  JQ --> PY
  TD --> PY
  OFF -. 手で転記 .-> CODE
  WEB --> AG
  PY -- 入力・予定・判断を固定 --> REC
  AG -- news.json・ai.json --> REC
  CODE -. コード・設定・予定表 .-> PY
  USER -- VS Code / Remote Control --> CHAT
  CHAT -- 読む・説明する・コードを直す --> CODE
  CHAT -- 読むだけ --> REC
```

- **データの取得**はすべて Python が行う。AI エージェントが外部から取るのは、判断の夜に集めるニュースだけ。
- **予定表**（[events.json](../market-events/events.json)）は、エージェントが公式ページを確かめて手で更新し、コードのリポジトリに置く。
- **AI のモデル**をアプリの中から呼ぶ前提はない。判断は AI エージェントが JSON に書き、Python がそれを検査して固定する（[README の方針](../../README.md)）。

## 役割の分担

| 担当 | すること | しないこと |
| --- | --- | --- |
| Python（`stockpilot`） | データの取得、指標・期待値・下振れの計算、判断の形式と根拠の検査、株数の決定、台帳の固定、採点 | 文章の解釈、ニュースの評価 |
| 日次の自動実行（`daily_record.py` → `agent_run.py`） | 決まった時刻に記録を作り、ヘッドレスの Claude Code に判断を書かせ、`records/` にコミットする | 台帳の書き換え、コードのリポジトリへのコミット |
| ヘッドレスの Claude Code | ニュースを集めて `news.json`、銘柄ごとの判断を `ai.json` に書く。書き込めるのはその日のフォルダだけで、シェル・git は使えない | 数字の計算、ほかのファイルの変更 |
| 対話中の AI エージェント | 台帳を読んで説明する、採点を見て改善案を出す、コード・文書・予定表を直す | 台帳の判断を手で書く・直す（[AGENTS.md](../../AGENTS.md)） |
| 利用者 | 結果を見て、実際に売買するかを決める。ルール変更や公開の判断 | — |

## データの置き場所

コードと記録は別の Git リポジトリに分けている。記録の側には、毎日の自動実行だけがコミットする。

```mermaid
flowchart TB
  subgraph CODE["コードのリポジトリ（StockPilot）"]
    S["stockpilot/ ・ scripts/ ・ tests/"]
    CFG["docs/forward/config.json<br/>journal.md（採否の基準）"]
    EV["docs/market-events/events.json"]
    AN["docs/analysis/（過去の検証）"]
    L1["docs/forward/ledger →"]
    L2["docs/forward-v2/ledger →"]
  end
  subgraph REC["記録のリポジトリ（records/、コード側では無視）"]
    F1["forward/ledger/日付/"]
    F2["forward-v2/ledger/日付/"]
    SC["screen-ledger/日付.json"]
    SW["swing-ledger/日付.json"]
    PK["picks/records/"]
    CARD["各 scorecard.json"]
  end
  subgraph DATA["data/（git の外のキャッシュ）"]
    RAW["全銘柄の日足・スクリーニングの元データ"]
  end
  L1 -. シンボリックリンク .-> F1
  L2 -. シンボリックリンク .-> F2
```

| 場所 | 中身 | 変更するのは |
| --- | --- | --- |
| コードのリポジトリ | プログラム、設定、予定表、採否の基準（journal）、過去の検証、文書 | 対話中のエージェントと利用者 |
| `records/` | 日々の台帳と採点（[records/README.md](../../records/README.md)） | 日次の自動実行と採点コマンド |
| `data/` | 全銘柄の日足などのキャッシュ。消えても取り直せる | Python |

## 1日分の台帳

日次の判断台帳（`docs/forward/ledger/<日付>/`）は、次の5つのファイルでできている。どれも一度書いたら上書きしない。

```mermaid
flowchart LR
  I["input.json<br/>株価・決算・割安さ・<br/>期待値・下振れ"] --> C["context.json<br/>近い予定と<br/>推定決算日"]
  C --> N["news.json<br/>集めたニュースと<br/>調べた範囲"]
  N --> A["ai.json<br/>銘柄ごとの判断・理由・<br/>根拠ID・予想騰落率"]
  A --> D["decision.json<br/>4戦略の目標株数と<br/>各ファイルのハッシュ"]
  D -.-> SC["scorecard.json<br/>満期ごとの答え合わせ"]
```

- `input.json` と `context.json` は Python が作る。同じデータからは同じ内容になる。
- `news.json` と `ai.json` はヘッドレスの Claude Code が書く。`forward commit` が次を検査し、通らなければ固定しない。
  - ニュースの取得時刻が、大引けから翌営業日の寄付きまでの間にあるか。
  - 公表時刻が取得時刻より前か。
  - 出典の URL が https か。
  - 根拠IDが、実際にある入力・予定・ニュースを指しているか。
- `decision.json` には、ほかの4ファイルのハッシュと、そのときのコードのコミットを残す。後から入力や判断を差し替えると分かる。

## 時点を守る原則

検証の信頼性は、「判断した時点で知り得た情報だけを使ったか」で決まる。

- **データの締切**：株価は判断日の大引けまで、財務は公表時刻が判断時刻より前のものだけを使う。
- **約定**：判断の翌営業日の始値で売買したとみなす。費用は片道0.1%。
- **AI の知識**：Claude の知識の締切（2026-06）より後の相場で判断するので、AI が結果を覚えていることはない。過去の日付で予測を作るときは、[予測・判断の検証スキル](../../.claude/skills/stockpilot-forecast-review/SKILL.md) の「事後情報の混入を防ぐ」に従う。
- **基準は先に決める**：ルールを変えるときは、採用の基準を結果を見る前に [journal.md](../forward/journal.md) に書く。

## 主なモジュール

| 分類 | モジュール | 役割 |
| --- | --- | --- |
| 取得 | [jquants.py](../../stockpilot/jquants.py)・[market.py](../../stockpilot/market.py) | J-Quants API V2 の取得と、市場ごとの設定（通貨・時刻・しきい値） |
| | [history.py](../../stockpilot/history.py)・[swing_data.py](../../stockpilot/swing_data.py) | 過去の日足の取得とキャッシュ |
| | [evidence.py](../../stockpilot/evidence.py)・[company_news.py](../../stockpilot/company_news.py)・[policy_news.py](../../stockpilot/policy_news.py)・[macro.py](../../stockpilot/macro.py)・[overseas.py](../../stockpilot/overseas.py)・[supply.py](../../stockpilot/supply.py) | 判断時点の開示・政策・海外市場・需給の材料 |
| 計算 | [quantitative.py](../../stockpilot/quantitative.py) | 値動きの指標、過去の騰落からの期待値と下振れ |
| | [valuation.py](../../stockpilot/valuation.py)・[fundamentals.py](../../stockpilot/fundamentals.py) | 割安さ、決算の進み具合、決算日・権利落ち日の推定 |
| | [market_calendar.py](../../stockpilot/market_calendar.py) | 予定された出来事を、何営業日後に効くかに直す |
| 判断と配分 | [decision.py](../../stockpilot/decision.py)・[portfolio.py](../../stockpilot/portfolio.py)・[review.py](../../stockpilot/review.py) | 新規・保有の評価と配分案の比較（手動の分析用） |
| 台帳 | [forward.py](../../stockpilot/forward.py) | 日次の判断台帳の準備・検査・固定・採点 |
| | [screen_ledger.py](../../stockpilot/screen_ledger.py)・[swing_ledger.py](../../stockpilot/swing_ledger.py)・[picks.py](../../stockpilot/picks.py) | 全銘柄の順位・スイングの型・外部推奨の台帳 |
| | [agent_run.py](../../stockpilot/agent_run.py) | ヘッドレスの Claude Code を起動し、判断を書かせて検査に通す |
| 過去の検証 | [backtest.py](../../stockpilot/backtest.py)・[diagnostics.py](../../stockpilot/diagnostics.py)・[swing.py](../../stockpilot/swing.py)・[candidates.py](../../stockpilot/candidates.py) | 日次売買の再生、スイングの型の全銘柄再生、候補スクリーニング |
| 任意 | [analysis.py](../../stockpilot/analysis.py)・[openai_analyzer.py](../../stockpilot/openai_analyzer.py) | アプリからモデル API を呼ぶ分析（今は使っていない） |

コマンドの使い方は [コマンドと機能の詳細](../commands.md) にある。

## 初期案との違い

初期案（[initial-plan.md](initial-plan.md)・[architecture.drawio](architecture.drawio)）では、日報を PostgreSQL に保存し、OpenAI のモデルをアプリから呼び、スマホから Web API で照会する構成だった。現在は次のように変えている。

| 初期案 | 現在 | 理由 |
| --- | --- | --- |
| 日報を PostgreSQL に保存 | `records/` の JSON を git で固定 | 量が少なく、変更履歴とハッシュで「書き換えていない」ことを示しやすい |
| アプリから OpenAI を呼ぶ | AI エージェントが JSON を書き、アプリが検査する | 判断をエージェントの種類に依存させない |
| スマホから Web API で照会 | Claude Code の Remote Control で台帳を読む | 照会のためのサーバーを持たずに済む |
| 24時間のニュース巡回 | 判断の夜にエージェントが集める | 判断時点の情報になる。巡回の要否は記録がたまってから決める（[ニュース収集の設計](news-collection.md)） |

PostgreSQL のコンテナは残している。記録の量が増えたり、日をまたいだ検索が必要になったりしたら、JSONB で使う。
