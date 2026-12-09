# スイングの型の前向き台帳

2026-12-01 から、[スイングの型](../analysis/swing-setups/README.md)のシグナルを毎営業日保存する。対象は v1 の A・B・C と、v2 の A2・C2。判断日は Claude の知識の締切（2026-06）より後なので、事後情報は混入しない。ルールと判定基準は [protocol-v2.md](../analysis/swing-setups/protocol-v2.md)。

2026-12-09 から、StockPilot の主な目標は数日〜数週間で売るスイングトレードになった。この台帳は、仕掛けから手仕舞いまでを決まったルールで測る唯一の前向き検証で、その目標に最も近い。判定の時期と基準は変えない。

## 毎営業日（17:00 JST 以降）

Mac の launchd で自動実行している（[設定](../../scripts/launchd/README.md)）。手動で実行する場合は次のとおり。

```bash
python -m stockpilot swing-ledger record    # <日付>.json（git）。日足は data/swing/（git外）に追記
```

- `<日付>.json` には、型ごとにシグナルを出した銘柄（調整後終値・ATR20・安値）、TOPIX が SMA200 より上か、流動性条件を満たした銘柄数、その日の日足ファイルのハッシュを入れる。記録済みの日は上書きできない。
- 翌営業日の 9:00 以降に記録した場合は `late: true` になる。
- `data/swing/` がない環境で初めて実行すると、2021-12 からの日足をすべて取得する（約35分）。

## 途中経過の採点

```bash
python -m stockpilot swing-ledger score     # scorecard.json
```

- 記録したシグナルを、過去検証と同じ約定・費用・手仕舞いのルールで売買したとみなして集計する。手仕舞い済みと建玉中を分け、TOPIX・無作為の対照との差を出す。
- `signals_changed_since_recorded` は、今のデータでシグナルを計算し直すと記録と違う日。J-Quants が後から値を直した場合に出る。採点には記録したシグナルを使う。
- 採否は、protocol-v2.md が定める判定時期に1回だけ決める。それまでの数字は途中経過で、`checkpoint_reached` が true になった最初の月末が判定日になる。
