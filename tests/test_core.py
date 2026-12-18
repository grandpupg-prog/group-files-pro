import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from core import (  # noqa: E402
    State,
    clean_title,
    clean_url,
    detect_category,
    detect_level,
    filter_posts,
    parse_ext_filter,
)


class HelpersTest(unittest.TestCase):
    def test_clean_url_strips_tracking_only(self):
        url = (
            "https://www.facebook.com/groups/law82/permalink/123/"
            "?__cft__[0]=abc&__tn__=%2CP-R&multi_permalinks=9"
        )
        self.assertEqual(
            clean_url(url),
            "https://www.facebook.com/groups/law82/permalink/123/"
            "?multi_permalinks=9",
        )

    def test_clean_title_version_suffix(self):
        self.assertEqual(clean_title("كشف الأسماء.pdf · إصدار ١"), "كشف الأسماء.pdf")
        self.assertEqual(clean_title("  ملف   مهم.rar  "), "ملف مهم.rar")

    def test_filter_posts(self):
        rows = [
            {"Title": "أ.pdf", "URL": "https://www.facebook.com/groups/g/permalink/1/"},
            {"Title": "أ.pdf", "URL": "https://www.facebook.com/groups/g/permalink/1/"},
            {"Title": "ب.rar", "URL": "https://www.facebook.com/groups/g/permalink/2/"},
            {"Title": "شخص", "URL": "https://www.facebook.com/groups/g/user/3/"},
            {"Title": "المجموعات", "URL": "https://www.facebook.com/groups/"},
            {"Title": "ج.pdf · إصدار ١",
             "URL": "https://www.facebook.com/groups/g/permalink/4/"},
        ]
        posts = filter_posts(rows)
        self.assertEqual([p["Ext"] for p in posts], [".pdf", ".rar", ".pdf"])
        self.assertEqual(len(filter_posts(rows, {".pdf"})), 2)

    def test_detect_level_and_ext_filter(self):
        self.assertEqual(detect_level("قائمة المستوى الرابع انتظام.pdf"),
                         "المستوى الرابع")
        self.assertEqual(detect_level("ملف عام.pdf"), "غير مصنف")
        self.assertEqual(detect_category("قائمة أرقام الجلوس.pdf"), "قوائم وأكواد")
        self.assertEqual(detect_category("ملخص محاضرة.pdf"), "محاضرات وملخصات")
        self.assertEqual(parse_ext_filter("pdf,rar"), {".pdf", ".rar"})
        self.assertIsNone(parse_ext_filter(None))


class StateTest(unittest.TestCase):
    def test_state_flow_and_legacy_migration_once(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp = Path(tmp)
            state = State(tmp / "state.db")
            state.upsert_many([
                {"Title": "أ.pdf", "URL": "https://x/permalink/1/", "Ext": ".pdf"},
                {"Title": "ب.rar", "URL": "https://x/permalink/2/", "Ext": ".rar"},
            ])
            done = tmp / "completed.txt"
            done.write_text("https://x/permalink/1/\n", encoding="utf-8")
            state.migrate_legacy(done, tmp / "failed.txt")
            self.assertEqual(state.counts(),
                             {"pending": 1, "completed": 1, "failed": 0, "total": 2})

            # A later failure must not be overwritten by re-running migration.
            state.mark("https://x/permalink/1/", "failed", error="gone")
            state.migrate_legacy(done, tmp / "failed.txt")
            self.assertEqual(state.counts()["failed"], 1)

            queue = state.select(["pending"], ext_filter={".rar"}, limit=1)
            self.assertEqual(queue[0]["title"], "ب.rar")
            report = state.export_report(tmp / "report.csv")
            self.assertIn("أ.pdf", report.read_text(encoding="utf-8-sig"))
            state.close()


if __name__ == "__main__":
    unittest.main()
