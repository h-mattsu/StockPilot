# 日次記録の定期実行（Mac の launchd）

平日 17:30 と 21:00（再試行）に、Mac の launchd がこのリポジトリの dev container 内で [daily_record.py](../daily_record.py) を実行する。

| 処理 | 内容 |
| --- | --- |
| 休場日・記録済み | 何もしない |
| `forward prepare` | 17:00 を過ぎた最新の取引日の入力を固定する |
| `screen-ledger record` → `verify` | 未記録の取引日（直近5営業日まで。2026-12-01 より前は遡らない）を記録して照合する |
| `swing-ledger record` | 未記録の取引日（同上）のスイングの型のシグナルを記録する |
| コミット | このスクリプトが書いたファイルだけを `git commit --only` でコミットする。プッシュはしない |

AI判断（`ai.json`）と `forward commit` は自動化しない。翌営業日の 9:00 までに Claude が入力を読んで書く。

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
