@AGENTS.md

## Claude Code での補足

- AGENTS.md が参照する `.agents/skills/` は Codex 用。Claude Code では `.claude/skills/` にある同名のスキル（[stockpilot-requirements](.claude/skills/stockpilot-requirements/SKILL.md)・[stockpilot-forecast-review](.claude/skills/stockpilot-forecast-review/SKILL.md)）を使う。共通の方針を変えたら両方を揃える。
- テストは `python -m unittest discover -s tests`。
- 過去の日付で予測・判断を作るときは、Claude の学習データに実績が含まれている可能性がある。[stockpilot-forecast-review](.claude/skills/stockpilot-forecast-review/SKILL.md) の「事後情報の混入を防ぐ」に従う。
