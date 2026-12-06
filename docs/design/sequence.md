# シーケンス

StockPilot の処理を、時間の順に示す。構成要素とデータの置き場所は [アーキテクチャ](architecture.md) にある。初期案のシーケンス（PostgreSQL・Codex Remote を前提にしたもの）は [initial-plan.md](initial-plan.md) に残している。

## 1日の流れ

```mermaid
flowchart LR
  A["15:30<br/>大引け"] --> B["17:00<br/>J-Quants の<br/>当日分が揃う"]
  B --> C["17:30<br/>入力・予定・順位・<br/>シグナルを固定"]
  C --> D["続けて<br/>ニュース収集と<br/>AI 判断"]
  D --> E["検査に通れば<br/>株数を固定"]
  E --> F["翌 9:00<br/>始値で約定と<br/>みなす"]
  F --> G["5〜120営業日後<br/>実績と照合"]
  D -. 失敗 .-> R["21:00・翌 8:00<br/>に再試行"]
  R -.-> E
```

## 日次記録（自動）

平日 8:00・17:30・21:00 に Mac の launchd が起動する。記録済みなら何もしないので、通常は 17:30 の1回で終わる。

```mermaid
sequenceDiagram
    autonumber
    participant LD as launchd（Mac）
    participant DR as daily_record.py
    participant PY as stockpilot（Python）
    participant JQ as J-Quants
    participant AG as Claude Code（ヘッドレス）
    participant WEB as Web（報道・公式発表）
    participant REC as records/（git）

    LD->>DR: コンテナ内で起動
    DR->>JQ: 取引カレンダー
    JQ-->>DR: 直近の取引日
    alt 休場日、または記録済み
        DR-->>LD: 何もしない（未プッシュがあればプッシュ）
    else 未記録の取引日がある
        DR->>PY: forward prepare（v1・v2）
        PY->>JQ: 株価・財務
        PY-->>DR: input.json
        DR->>PY: forward context
        PY-->>DR: context.json（予定と推定決算日）
        DR->>PY: screen-ledger record・verify
        DR->>PY: swing-ledger record
        DR->>PY: TDnet の見出し（対象銘柄と比較相手）
        DR->>AG: claude -p（その日のフォルダだけ書き込み可）
        AG->>WEB: 市場・業種・銘柄のニュースを検索
        WEB-->>AG: 記事
        AG-->>DR: news.json・ai.json
        DR->>PY: forward commit（検査して株数を固定）
        alt 検査に通った
            PY-->>DR: decision.json
            DR->>PY: v2 に news・ai を写して forward commit
        else 通らなかった
            DR->>AG: エラーを渡して1回だけ直させる
            Note over DR,AG: それでも通らなければ data/agent-rejected/ に移し、<br/>次の実行でやり直す。21:00 以降は AI 判断なし（ai_missing）で固定
        end
        DR->>REC: 書いたファイルだけをコミット
        opt records に origin がある
            DR->>REC: プッシュ
        end
    end
    DR-->>LD: 終了コード（0以外なら macOS の通知）
```

- 翌営業日の 9:00 を過ぎた日は、判断を作らない。
- 電源が切れていた日の順位とシグナルは、次の実行で遡って記録する（直近5営業日まで）。
- 詳細は [日次記録の定期実行](../../scripts/launchd/README.md) と [前向き検証](../forward/README.md)。

## 採点（手動、週1回程度）

```mermaid
sequenceDiagram
    participant U as 利用者・対話中のエージェント
    participant PY as stockpilot（Python）
    participant JQ as J-Quants
    participant REC as records/

    U->>PY: forward score（screen-ledger・swing-ledger・picks も同様）
    PY->>REC: 固定済みの台帳を読む
    PY->>JQ: 判断後の株価・配当
    PY->>PY: 満期（5・10・20・60・120営業日）ごとに照合
    Note over PY: 予想の誤差・方向の的中・銘柄の順位相関、<br/>4戦略の資産推移（単純保有・TOPIX 連動・定量のみ・AI 併用）
    PY->>REC: scorecard.json
    U->>U: ずれの傾向を journal.md に記録。<br/>ルール変更は基準を先に書いてから
```

## 外出先から結果を聞く

照会用のサーバーは持たない。Claude Code の Remote Control で、Mac で動いているセッションにつなぎ、台帳をそのまま読ませる。

```mermaid
sequenceDiagram
    actor U as 利用者（スマホ）
    participant RC as Remote Control
    participant CC as Claude Code（Mac のセッション）
    participant REC as records/

    U->>RC: 今日の判断はどうだった？
    RC->>CC: 質問を渡す
    CC->>REC: その日の input・news・ai・decision を読む
    REC-->>CC: 固定済みの記録
    CC-->>RC: 判断・理由・根拠を要約（台帳は書き換えない）
    RC-->>U: 回答
```

## 個別の分析（手動）

台帳とは別に、銘柄と判断日時を指定して、新規購入・保有の継続・配分を比べられる。

```mermaid
flowchart TD
    E["evidence<br/>判断時点の株価・決算・開示・政策"] --> Q["quantify<br/>期待値・下振れの定量入力"]
    E --> H["decision（保有）<br/>購入理由・残りの期間・下落リスク"]
    E --> N["decision（新規）<br/>買い条件・期待収益・下落リスク"]
    Q --> P["portfolio<br/>現金・費用・集中・下振れで比較"]
    H --> P
    N --> P
    P --> R["利用者が確認<br/>現状維持と見送りも候補"]
```

AI の判断は、エージェントが書いた JSON を `--assessment` で検査して使う。使い方は [コマンドと機能の詳細](../commands.md)、検証結果は [資産配分の検証](../analysis/portfolio-validation/README.md) と [日次バックテスト](../analysis/daily-backtest/README.md)。
