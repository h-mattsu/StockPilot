import json
from copy import deepcopy
from datetime import datetime
from pathlib import Path
import unittest

from stockpilot.supplemental import changes, select_materials


class SupplementalTests(unittest.TestCase):
    def test_sony_correction_respects_publication_date(self):
        path = Path(__file__).resolve().parents[1] / "docs/analysis/medium-term-materials/sony-materials.json"
        manifest = json.loads(path.read_text(encoding="utf-8"))
        code = manifest["code"]
        before = datetime.fromisoformat("2025-12-05T23:59:00+09:00")
        at_cutoff = datetime.fromisoformat("2026-05-08T14:59:59+00:00")
        after = datetime.fromisoformat("2026-05-08T15:00:00+00:00")
        original, _ = select_materials(manifest, code, before)
        same_day, _ = select_materials(manifest, code, at_cutoff)
        refreshed, _ = select_materials(manifest, code, after)
        self.assertEqual(len(original), 2)
        self.assertEqual(len(same_day), 4)
        correction = refreshed[-1]
        self.assertEqual(len(correction["corrects"]), 2)
        self.assertEqual(refreshed[0], original[0])
        previous = dict(code=code, as_of=before.isoformat(),
                        sources={"supplemental_materials": {"items": original}})
        self.assertEqual(len(changes(previous, refreshed, code, after)["added"]), 3)
        edited = deepcopy(manifest)
        edited["items"][0]["note"] += " 追記。"
        updated, _ = select_materials(edited, code, after)
        self.assertEqual(changes(previous, updated, code, after)["changed"], [original[0]["id"]])
        with self.assertRaises(ValueError):
            changes(previous, refreshed, "72030", after)
