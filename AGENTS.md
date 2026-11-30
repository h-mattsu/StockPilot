# StockPilot での作業

分析の要件・実装には [stockpilot-requirements](.agents/skills/stockpilot-requirements/SKILL.md)、予測・評価・実績照合には [stockpilot-forecast-review](.agents/skills/stockpilot-forecast-review/SKILL.md) を使う。

投資分析は共通の時点付きデータを取得し、新規銘柄の評価と保有銘柄の再評価に分ける。両方が揃ったら保有・現金・売買費用・集中・下振れをポートフォリオ全体で照合し、利用者が判断するための案を出す。日々の判断には現状維持と見送りも含める。[全体の流れ](docs/design/sequence.md)

ソースコードや分析用SKILLを変更したら、変更に対応するテストと実行例を通す。予測ルールや判断手順を変更した場合は、可能なら未使用の銘柄・日付で予測と比較基準を固定し、実績と照合する。検証結果、コミット、未コミットの変更、検証できなかった範囲を報告する。

本システムは1営業日1回の判断を前提に、スイングと中期投資を対象とする。定量値はプログラムで再現できる根拠を保存し、AIは定性材料の解釈を担当する。予測検証では調整期間と評価期間を固定し、判断後の次の取引日始値を使う。5・10・20・60・120営業日を照合し、日次売買は単純保有・TOPIX連動と同条件で比較する。[バックテストの手順](docs/analysis/daily-backtest/README.md)
