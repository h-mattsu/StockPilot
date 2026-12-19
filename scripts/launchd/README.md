# 日次記録の定期実行（Mac の launchd）

平日 7:00（寄付き前の最後の再試行と確認）・8:40（朝の開示の再確認）・17:30・21:00（再試行）に、Mac の launchd がこのリポジトリの dev container 内で [daily_record.py](../daily_record.py) を実行する。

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
| `forward commit` | 検査に通れば `decision.json` を作り、3ファイルを記録と一緒にコミットする。通らなければエラーを渡して1回だけ直させる。それでも通らなければ2ファイルを `data/agent-rejected/`（git 外）に移し、次の実行でやり直す。AI が失敗して何も書かなかった場合も同じ。Claude の CLI が見つからない場合も同じ。21:00 以降の実行で通らなければ、`--ai-missing` で AI 判断なし（`ai_missing`）として固定する。J-Quants の一時的な失敗（終了コード3）のときは、検査に通るはずの2ファイルを残して次の実行に任せる |
| v2 | v1 が封印済みで入力のハッシュが同じなら、v1 と同じ方式（通常か AI 判断なし）で確定する。v1 の `news.json`・`ai.json` を排他的に写し、v2 に別の内容が残っていれば `data/agent-rejected/` に移す。確定後、v2 のニュース・AI のハッシュが v1 と同じことを確かめる |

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
- **途中で止まった場合**：同時に動くのは1つだけ（`records/.git/stockpilot-daily-record.lock`。同じ記録用リポジトリを使うすべての checkout で共有）。保存したがコミットしていない台帳のファイルは、次の実行が検査してからコミット・プッシュする（前向き台帳は入力・予定・判断・封印の規則とハッシュ、順位は全項目の再現、スイングは全項目とバーのハッシュ）。`seal.json` を作る前に止まった判断は、寄付き前なら同じファイルと市場データから判断を計算し直して全項目が一致したときだけ封印して回収し、寄付き後なら `decision.json`・`news.json`・`ai.json` を `data/agent-rejected/<日付>-unsealed-<台帳>/` に移して未確定とする（入力と予定は回収する）。v2 の日は v1 の日が検査に通り、方式・ニュース・AI・執行日が同じ（`match`）でなければ回収しない（v1 がない・入力が違う場合も回収しない）。コミットは、検査で読んだバイト列そのものから別の index で作り、ブランチが実行開始時のままのときだけ進める。検査の後でファイルが書き換えられても、その内容はコミットされず、作業ツリーの変更として次の実行を止める。寄付き後は新しい判断を作らない。ファイルは一時ファイルに書いてから名前を付け、フォルダも fsync する。残った一時ファイル（`.*.tmp`）は次の実行が消す。
- **記録済みファイルの変更**：git に記録済みの台帳ファイル（前向きの日次ファイル・順位・スイング）が変更・削除・改名されていたら、その実行は何もコミットせずに終了コード1で止まる。人が確認して戻すまで続く。`git status` 自体が失敗した場合も止まる。
- **失敗の通知**：終了コードが0以外なら macOS の通知を出す。AI 判断なしで固定した日（`ai_missing`）も失敗として通知する。
- **保有の通知**：保有の確認で売る条件に達したとき、監視銘柄が買う条件・やめる条件に達したとき、確認が失敗したときに、macOS の通知を出す（`holdings alerts`。同じ確認については1回だけ）。通知は日次の処理がすべて終わった後に出る。取引日の朝7時の実行では、前夜の米国（S&P500・NYダウ・NASDAQ・VIX）の騰落を1行で知らせる（`holdings preopen`）。Cboe・FREDのCSVで前夜の値が取れない指標は、既存のClaude Codeのログインでウェブ検索し、検索に失敗した場合はCodexでも確認する。新しい株価APIキーは不要。朝版には確認できた値と出典、古い値、未確認の指標を表示する。ウェブで確認したドル円は観測時刻付きの参考値。
- **朝の開示確認**：平日の7:00〜9:00の実行は、最初に必ず、監視中・保有中の銘柄の前営業日15:30以降の TDnet の開示を読む（`holdings disclosures`。J-Quants のキーや台帳の検査で止まる場合より前に行う）。結果は通知とページの先頭に出し、決算・業績予想・配当・増資・損失などの開示が出た銘柄は買い注文の候補から外す。読めなかったときは「未確認」と出し、問題なしとは書かない。8:40 の実行は、朝8:00〜8:30台に出る開示を拾うため。それより後の開示は入らない。
- **`run-daily.sh` や plist を変えたら** `sh scripts/launchd/install.sh` を再実行する。
