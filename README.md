# StockPilot

StockPilot は、国内外の株式情報を収集し、売買のタイミングを定期的に判定して、その結果を利用者に通知するためのアプリケーションです。

現在は初期設計の段階です。Python 3.12 と PostgreSQL 17 の開発環境を用意しています。情報収集・判定・通知はこれから実装します。

## 初期設計

初期案では、ローカルPCの `app` コンテナで定期実行・情報収集・売買判定・通知処理を行い、同じPCの `db` コンテナに記録します。Python アプリから外部サービスへ HTTPS で接続し、株式情報の取得、任意の AI 連携、通知の配信依頼を行います。この構成では PC とコンテナの稼働中に定期判定が動きます。

- [全体構成図（draw.io）](docs/design/architecture.drawio) — 1 枚目にローカルPCと外部サービスの境界・送受信データ、2 枚目にアプリ内の処理を示します。
- [定期判定と通知の流れ（Mermaid）](docs/design/sequence.md) — 1 銘柄を例に、利用者に通知が届く場合、条件に該当しない場合、データ不足で判定を見送る場合を示します。

## 設計で決めること

| 項目 | 主な問い |
| --- | --- |
| 情報収集 | 国内外のどの市場・銘柄から始め、どの情報をどこから取得するか。 |
| 定期判定 | 各市場の取引時間に合わせていつ判定し、何を売買タイミングの根拠にするか。 |
| 通知 | どの判定結果を、どの手段で、どのような根拠とともに届けるか。 |
| AI 連携 | どの入力を AI に渡し、返ってきた結果をどう利用・検証するか。 |

## Codex で要件を整理する

このリポジトリには、設計前の要件整理に使う [stockpilot-requirements](.agents/skills/stockpilot-requirements/SKILL.md) を用意しています。Codex の入力欄で次のように呼び出せます。

```text
$stockpilot-requirements 最初の通知が届くまでの流れに沿って、初版で決めるべき要件を整理してください。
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

## コンテナ内で Docker を使う

Dev Container をリビルドすると、Docker CLI と Compose が利用できます。DooD（Docker-outside-of-Docker）構成なので、コンテナ内の Docker コマンドは OrbStack などホスト側の Docker エンジンに対して実行されます。

```bash
docker version
docker compose version
```
