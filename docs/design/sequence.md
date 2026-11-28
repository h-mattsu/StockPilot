# 定期判定と通知の流れ（初期案）

利用者が、対象銘柄に売買条件が成立したことを、その根拠とともに受け取るまでを示す。[全体構成図](architecture.drawio)の情報収集・判定・通知処理は、初期案では 1 つの Python アプリケーション内で実行する。下図は 1 回の起動で 1 銘柄を確認する例。

ローカルPCでは、Python アプリが Compose ネットワーク内の `db:5432` に接続し、PostgreSQL が名前付きボリューム `postgres-data` にデータを保存する。現在の Compose 設定では DB ポートのホスト公開はない。定期実行を `app` コンテナに置くのは設計案で、現在の同コンテナは開発用に待機する。[Compose 設定](../../.devcontainer/compose.yaml)

外部との通信はアプリから開始し、各サービスの応答を同じ HTTPS 接続で受け取る想定。AI API は通知の説明文を作る場合の候補で、開発作業に使う Codex とは用途が異なる。通知サービスから利用者への配信は、アプリへの受付応答とは別の処理になる。

```mermaid
sequenceDiagram
    box rgb(235,246,242) ローカルPC
        participant Timer as 定期実行（app）
        participant App as Python アプリ（app）
        participant DB as PostgreSQL（db）
    end
    box rgb(238,242,246) 外部サービス
        participant Source as 株式データ API
        participant AI as AI API（任意）
        participant Channel as 通知 API
    end
    actor User as 利用者

    Timer->>App: 対象市場の判定処理を起動
    App->>Source: 市場・銘柄・対象時点を指定して取得
    Source-->>App: データとその基準時点、または欠損・エラー
    alt 判定対象時点のデータが揃っている
        App->>DB: 銘柄・市場・基準時点と取得データを保存
        App->>App: 売買条件を評価
        App->>DB: 判定結果と根拠を保存
        alt 通知対象の条件が成立
            opt AI による根拠の文章化を採用する場合
                App->>AI: 判定結果と根拠を渡す
                AI-->>App: 説明文の候補を返す
            end
            App->>Channel: 宛先と通知本文（銘柄・基準時点・判定結果・根拠）を送信
            Channel-->>App: 受付結果を返す
            App->>DB: 通知の受付結果を記録
            opt 通知サービスが配信に成功
                Channel-->>User: 売買タイミングと根拠を届ける
            end
        else 条件に該当しない
            Note over App: 「該当なし」の記録で終了
        end
    else データが不足、または対象時点より古い
        App->>DB: 判定見送りとその理由を記録
    end
```

最初の動作確認では、用意した 1 銘柄のデータで条件が成立したとき、通知の基準時点・判定結果・根拠が保存内容と一致することを確かめる。同じ例で対象時点のデータを欠損させた場合は、見送りの理由が記録され、売買通知が発生しないことを確かめる。

市場ごとの判定時刻、売買条件、同じ条件が続いた場合の再通知、利用する通知サービスは今後決める。AI に判定根拠を文章化させる箇所は、連携方法を検討するための一案。
