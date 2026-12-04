# 前向き検証 v2（単元未満株）

[v1](../forward/README.md) と同じ銘柄・費用・判断ルールで、売買の単位だけを1株にした台帳。v1 の単純保有が単元の制約で3銘柄しか持てず、比較が現金の多さで歪んだため、2026-12-04 の判断から並べて記録する。理由と採否の基準は [journal.md](../forward/journal.md) の「2026-12-04 宣言」。

- 入力は v1 と同じハッシュになる。日次記録が v1 の `news.json`・`ai.json` を写し、`forward commit --root docs/forward-v2` で固定する。
- 配当・分配金は v1 の [dividends.json](../forward/dividends.json) を共用する（シンボリックリンク）。
- 採点：`python -m stockpilot forward score --root docs/forward-v2`
