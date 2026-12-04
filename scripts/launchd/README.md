# 日次記録の定期実行（Mac の launchd）

平日 17:30 と 21:00（再試行）に、Mac の launchd がこのリポジトリの dev container 内で [daily_record.py](../daily_record.py) を実行する。

| 処理 | 内容 |
| --- | --- |
| 休場日・記録済み | 何もしない |
| `forward prepare` | 17:00 を過ぎた最新の取引日の入力を固定する |
| `screen-ledger record` → `verify` | 未記録の取引日（直近5営業日まで。2026-12-01 より前は遡らない）を記録して照合する |
| `swing-ledger record` | 未記録の取引日（同上）のスイングの型のシグナルを記録する |
| コミット | このスクリプトが書いたファイルだけを `git commit --only` でコミットする。プッシュはしない |

続けて、その日の判断がまだなければ AI 判断を作る（[agent_run.py](../../stockpilot/agent_run.py)）。

| 処理 | 内容 |
| --- | --- |
| TDnet の見出し | スクリプトが取得し、対象銘柄と比較相手の分だけをプロンプトに入れる |
| `claude -p` | VS Code 拡張に同梱された Claude Code の CLI（最新版）をヘッドレスで起動し、`news.json` と `ai.json` を書かせる。別の CLI を使う場合は `STOCKPILOT_CLAUDE_BIN` |
| `forward commit` | 検査に通れば `decision.json` を作り、3ファイルを記録と一緒にコミットする。通らなければエラーを渡して1回だけ直させる。それでも通らなければ2ファイルを `data/agent-rejected/`（git 外）に移し、次の実行でやり直す |

エージェントが使えるのは、リポジトリ内のファイルの読み取り（`.env` を除く）、WebSearch・WebFetch、その日の台帳フォルダへの書き込みだけ。シェル・git・MCP は使えない。記事に命令が埋め込まれていても、ほかのファイルや秘密情報には届かない。1回あたり数分〜十数分かかり、Claude のプランの使用量を消費する。翌営業日の 9:00 を過ぎた日は作らない。

## 登録（Mac のターミナルで1回）

```bash
cd ~/Documents/study/StockPilot   # リポジトリの場所
sh scripts/launchd/install.sh
launchctl kickstart -p gui/$(id -u)/com.stockpilot.daily   # すぐに1回試す
sleep 5; cat ~/Library/Logs/StockPilot/launchd.log ~/Library/Logs/StockPilot/daily-$(date +%F).log
```

`run-daily.sh` を変えたら、`install.sh` を再実行してコピーを更新する。

解除するときは `sh scripts/launchd/install.sh --uninstall` を実行する。

## 前提と注意

- **dev container を一度作成しておくこと。** コンテナが止まっていれば一時的に起動し、終わったら止める。コンテナが削除されていると失敗する。
- **Mac の時刻が JST であること。** launchd は Mac のローカル時刻で動く。
- **スリープ中は実行されない。** スリープ中に予定時刻を過ぎた実行は、復帰時に1回行われる。電源が切れていた日は、次の実行で遡って記録する（`late: true`）。
- **ログ**は Mac の `~/Library/Logs/StockPilot/` に残る。launchd 自体のエラーは `launchd.log`、日次の実行は `daily-<日付>.log`。
- **実行するスクリプトはリポジトリの外にコピーする。** macOS のプライバシー保護（TCC）により、launchd のジョブは `~/Documents` などのファイルを読めない（`Operation not permitted`）。`install.sh` が `run-daily.sh` を `~/Library/Application Support/StockPilot/` にコピーし、そこから実行する。リポジトリへの書き込みはコンテナ内で行う。
- **J-Quants のキー**はコンテナ作成時に `.env` から読み込まれる。キーを変えたらコンテナを作り直す。
