"""Source health, comment pagination, dashboard + telegram alert prep."""

import json
import tempfile
import unittest
from pathlib import Path

from dailybugbounties import alerts, enrich, health
from dailybugbounties.intelligence import Profile, assess, rank_personal
from dailybugbounties.models import Bounty


def bounty(**kw):
    base = dict(owner="acme", repo="tool", number=1, title="Add Python exporter",
                amount_usd=90.0, state="OPEN")
    base.update(kw)
    return Bounty(**base)


FUNDED = dict(sources=["algora"], verified_payer=True,
              body="Funded. USDT on TRC20 directly to your wallet. "
                   "No KYC. Contributors in Iran are eligible.")


class TestSourceHealth(unittest.TestCase):
    def test_failed_source_recorded_not_raised(self):
        report = health.HealthReport()
        out = health.run_source(report, "opire",
                                lambda: (_ for _ in ()).throw(RuntimeError("boom")))
        self.assertEqual(out, [])
        self.assertTrue(report.partial)
        self.assertEqual(report.failed, ["opire"])
        self.assertIn("RuntimeError", report.to_dict()["sources"][0]["error"])

    def test_ok_source_counts_items(self):
        report = health.HealthReport()
        self.assertEqual(len(health.run_source(report, "x", lambda: [1, 2])), 2)
        self.assertFalse(report.partial)


class TestCommentPagination(unittest.TestCase):
    def _repo(self, first, last, total):
        return {"stargazerCount": 10, "isArchived": False,
                "primaryLanguage": {"name": "Python"},
                "issue": {"state": "OPEN", "title": "t", "locked": False,
                          "labels": {"nodes": []}, "assignees": {"nodes": []},
                          "comments": {"totalCount": total, "nodes": first},
                          "comments_last": {"totalCount": total, "nodes": last},
                          "closedByPullRequestsReferences": {"totalCount": 0}}}

    def test_recent_attempt_beyond_first_page_counted(self):
        early = [{"id": "1", "author": {"login": "a"}, "body": "hello"}]
        recent = [{"id": "2", "author": {"login": "b"}, "body": "/attempt #1"},
                  {"id": "3", "author": {"login": "c"}, "body": "/claim"}]
        b = bounty()
        enrich.apply(b, self._repo(early, recent, total=3))
        self.assertEqual((b.attempts, b.claims, b.comments_scanned), (1, 1, 3))
        self.assertFalse(b.attempts_truncated)

    def test_overlap_deduped_and_truncation_flagged(self):
        page = [{"id": "1", "author": {"login": "a"}, "body": "/attempt"}]
        b = bounty()
        enrich.apply(b, self._repo(page, page, total=500))
        self.assertEqual(b.attempts, 1)
        self.assertTrue(b.attempts_truncated)
        self.assertIn("competition_partially_scanned",
                      assess(bounty(attempts_truncated=True), Profile()).warnings)


class TestAlertsDashboard(unittest.TestCase):
    def test_telegram_text_only_actionable(self):
        ranked = rank_personal([bounty(**FUNDED),
                                bounty(number=2, state="CLOSED", **FUNDED)], Profile())
        text = alerts.telegram_text(ranked)
        self.assertIn("واجد شرایط", text)
        self.assertEqual(text.count("Add Python exporter"), 1)

    def test_prepare_is_dry_run_until_marked(self):
        ranked = rank_personal([bounty(**FUNDED)], Profile())
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            first = alerts.prepare_alert(root, ranked)
            self.assertEqual(len(first["fresh"]), 1)
            self.assertFalse((root / "data" / "alerted.json").exists())
            # Re-preparing still shows it: dry run must not suppress alerts.
            self.assertEqual(len(alerts.prepare_alert(root, ranked)["fresh"]), 1)
            self.assertIn("واجد شرایط",
                          (root / "data" / "telegram-alert.txt").read_text())
            alerts.mark_alerted(root, first)
            self.assertEqual(alerts.prepare_alert(root, ranked)["fresh"], [])

    def test_dashboard_escapes_and_counts(self):
        ranked = rank_personal(
            [bounty(title="<script>alert(1)</script>", **FUNDED)], Profile())
        page = alerts.dashboard_html(ranked, "2026-12-29")
        self.assertNotIn("<script>alert(1)</script>", page)
        self.assertIn("واجد شرایط: 1", page)
        self.assertIn("localStorage", page)

    def test_send_without_env_is_false(self):
        self.assertFalse(alerts.send_telegram("hi", token="", chat_id=""))


if __name__ == "__main__":
    unittest.main()
