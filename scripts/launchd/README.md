# 日次記録の定期実行（Mac の launchd）

平日 8:00（寄付き前の最後の再試行と確認）・17:30・21:00（再試行）に、Mac の launchd がこのリポジトリの dev container 内で [daily_record.py](../daily_record.py) を実行する。

| 処理 | 内容 |
| --- | --- |
| 休場日・記録済み | 何もしない |
| `forward prepare`・`context` | 17:00 を過ぎた最新の取引日の入力と予定を、v1（`docs/forward`）と v2（`docs/forward-v2`）の両方に固定する。翌営業日の寄付きを過ぎた日は記録しない |
| `screen-ledger record` → `verify` | 未記録の取引日（直近5営業日まで。2026-12-01 より前は遡らない）を記録して照合する |
| `swing-ledger record` | 未記録の取引日（同上）のスイングの型のシグナルを記録する |
| コミット・プッシュ | このスクリプトが書いたファイルだけを、記録用リポジトリ `records/` に `git commit --only` でコミットし、`records` に `origin` があればプッシュする。コードのリポジトリにはコミットしない。プッシュに失敗したら次の実行で再び試す |

続けて、その日の判断がまだなければ AI 判断を作る（[agent_run.py](../../stockpilot/agent_run.py)）。

| 処理 | 内容 |
| --- | --- |
| TDnet の見出し | スクリプトが取得し、対象銘柄と比較相手の分だけをプロンプトに入れる |
| `claude -p` | VS Code 拡張に同梱された Claude Code の CLI（最新版）をヘッドレスで起動し、`news.json` と `ai.json` を書かせる。別の CLI を使う場合は `STOCKPILOT_CLAUDE_BIN` |
| `forward commit` | 検査に通れば `decision.json` を作り、3ファイルを記録と一緒にコミットする。通らなければエラーを渡して1回だけ直させる。それでも通らなければ2ファイルを `data/agent-rejected/`（git 外）に移し、次の実行でやり直す。AI が失敗して何も書かなかった場合も同じ。21:00 以降の実行で通らなければ、`--allow-ai-missing` で AI 判断なし（`ai_missing`）として固定する |
| v2 | v1 と入力のハッシュが同じなら、v1 の `news.json`・`ai.json` を写して `forward commit --root docs/forward-v2` を実行する |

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
- **J-Quants のキー**はコンテナ作成時に `.env` から読み込まれる。キーを変えたらコンテナを作り直す。`daily_record.py` は、環境変数にないキーを `.env` からも読む。
- **プッシュの認証**：VS Code がコンテナに接続している間は、VS Code の認証情報でプッシュできる。閉じている間もプッシュするには、`.env` に `STOCKPILOT_GITHUB_TOKEN`（記録用リポジトリの Contents: Read and write だけを許可した fine-grained token）を入れる。トークンはコマンドラインではなく環境変数で git に渡す。
- **途中で止まった場合**：同時に動くのは1つだけ（`data/daily_record.lock`）。保存したがコミットしていない台帳のファイルは、次の実行が検査してからコミット・プッシュする（前向き台帳は `decision.json` のハッシュ、順位は再現、スイングは JSON として読めること）。寄付き後は新しい判断を作らないが、確定済みのファイルの回収は続ける。ファイルは一時ファイルに書いてから名前を付けるので、書きかけのファイルは台帳に現れない。
- **失敗の通知**：終了コードが0以外なら macOS の通知を出す。AI 判断なしで固定した日（`ai_missing`）も失敗として通知する。
- **`run-daily.sh` や plist を変えたら** `sh scripts/launchd/install.sh` を再実行する。
