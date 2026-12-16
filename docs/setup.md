# 開発環境と準備

[README](../README.md) から移した、API キーの設定・Dev Container・会話履歴の保存・Docker の手順。

## 国内株分析の準備

1. リポジトリ直下に `.env` がない場合は `cp -n .env.example .env` で作成し、`JQUANTS_API_KEY` を設定します。アプリからモデル API を直接呼ぶ場合はその提供元のキー（現在の実装では `OPENAI_API_KEY`）、判断時点のドル円・米国金利を取得する場合は `FRED_API_KEY` も設定します。
2. Dev Container の作成時に、Compose が `.env` を `app` の環境変数に読み込みます（Docker Compose 2.24 以降）。既存のコンテナで試す場合や起動中にキーを変更した場合は、リポジトリ直下の Bash で次を実行すると、そのターミナルで使えます。 [Docker Compose の環境変数設定](https://docs.docker.com/compose/how-tos/environment-variables/set-environment-variables/#use-the-env_file-attribute)

```bash
set -a
source .env
set +a
```

J-Quants は Light プランで、2021-12-01 以降の日足を当日分まで取得できます。Claude Code からは [.mcp.json](../.mcp.json) の J-Quants MCP サーバーでもデータを参照できます。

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

Claude Code の設定とスキルは [CLAUDE.md](../CLAUDE.md) と `.claude/skills/` にあります。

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

## Mac の Codex アプリから SSH でつなぐ

Dev Container の中で SSH サーバーが動き、Mac の `127.0.0.1:2222` からだけ接続できます。公開鍵認証のみで、パスワードと root のログインは拒否します。`codex` はイメージに入っています（版は [Dockerfile](../.devcontainer/Dockerfile) で固定）。

この鍵を持つ人は、コンテナ内の sudo と Mac の Docker を使えます。秘密鍵は Mac の外に出さず、パスフレーズを付けてください。

1. Mac のターミナルで鍵を作り、**公開鍵だけ**を共有フォルダに置きます。

   ```bash
   ssh-keygen -t ed25519 -f ~/.ssh/stockpilot_devcontainer
   mkdir -p ~/.config/stockpilot-ssh
   cp ~/.ssh/stockpilot_devcontainer.pub ~/.config/stockpilot-ssh/authorized_keys
   lsof -nP -iTCP:2222 -sTCP:LISTEN   # 何も出なければ 2222 番は空いている
   ```

2. Mac の `~/.ssh/config` に追加します。

   ```
   Host stockpilot-dev
     HostName 127.0.0.1
     Port 2222
     User vscode
     IdentityFile ~/.ssh/stockpilot_devcontainer
     IdentitiesOnly yes
     AddKeysToAgent yes
     UseKeychain yes
     ForwardAgent no
   ```

3. VS Code で **Dev Containers: Rebuild Container** を実行します。日次の自動実行（平日 8:00・17:30・21:00）と重ならない時間に行います。
4. Mac のターミナルで確認します。

   ```bash
   ssh stockpilot-dev 'bash -lc "command -v codex python; codex --version; codex login status"'
   docker port stockpilot_devcontainer-app-1   # 22/tcp -> 127.0.0.1:2222 だけならよい
   ```

   `Not logged in` と出たら、`ssh -t stockpilot-dev codex login --device-auth` でログインします。
5. Codex アプリの **Settings > Connections** で `stockpilot-dev` を有効にし、フォルダに `/workspaces/StockPilot` を選びます。[公式の説明](https://learn.chatgpt.com/docs/remote-connections)

- **再構築後**：ホスト鍵は Docker ボリューム `ssh-host-keys`、公開鍵は Mac の `~/.config/stockpilot-ssh` にあるので、設定し直す必要はありません。
- **公開鍵を変えたとき**：コンテナ内で `sudo start-sshd` を実行します。
- **つながらないとき**：`docker logs stockpilot_devcontainer-app-1` に `start-sshd` や `sshd` のエラーが出ていないか見ます。
- **VS Code を閉じたとき**：`app` と `db` は動き続けます（`shutdownAction: none`）。Mac や OrbStack の再起動後に止まっていたら `docker start stockpilot_devcontainer-db-1 stockpilot_devcontainer-app-1` で起動します。止めるときは同じ名前で `docker stop` を使います。`docker compose down -v` は PostgreSQL のデータも消すので使いません。
