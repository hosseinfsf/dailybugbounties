"""DailyBounty Intelligence layer: eligibility / payment / KYC / scoring."""

import unittest

from dailybugbounties.intelligence import (
    Profile, assess, extract_payment, filter_by_skills, matched_skills,
    rank_personal)
from dailybugbounties.models import Bounty

IR = Profile()  # Iran, python/telegram/ocr/qa/windows, USDT+USDC, no KYC


def bounty(**kw):
    base = dict(owner="acme", repo="tool", number=1, title="Add Python exporter",
                amount_usd=90.0, state="OPEN")
    base.update(kw)
    return Bounty(**base)


FUNDED_USDT = dict(
    sources=["algora"], verified_payer=True, paid_before=3,
    body="Funded bounty. Paid in USDT on TRC20 directly to your wallet. "
         "No KYC. Contributors in Iran are eligible.")


class TestPaymentExtraction(unittest.TestCase):
    def test_usdc_solana_network_recorded(self):
        pay = extract_payment(bounty(body="Reward: 50 USDC on Solana."))
        self.assertEqual((pay.method, pay.asset, pay.network),
                         ("crypto", "USDC", "SOLANA"))

    def test_proposed_amount_is_not_confirmed(self):
        pay = extract_payment(bounty(
            title="[$90] Feishu integration",
            body="I propose a $90 bounty, paid via USDT TRC20 if the "
                 "maintainer agrees."))
        self.assertEqual(pay.evidence, "proposed")

    def test_kyc_unknown_stays_unknown(self):
        self.assertIsNone(extract_payment(bounty(body="Paid via platform.")).kyc)

    def test_min_withdrawal_parsed(self):
        pay = extract_payment(bounty(body="Minimum withdrawal $50 via USDC."))
        self.assertEqual(pay.min_withdrawal_usd, 50.0)


class TestEligibility(unittest.TestCase):
    def test_funded_usdt_trc20_is_eligible(self):
        a = assess(bounty(**FUNDED_USDT), IR)
        self.assertEqual(a.verdict, "eligible")
        self.assertGreater(a.score, 59)

    def test_closed_issue_ineligible(self):
        a = assess(bounty(state="CLOSED", **FUNDED_USDT), IR)
        self.assertEqual((a.verdict, a.score), ("ineligible", 0.0))
        self.assertIn("issue_closed", a.reasons)

    def test_country_excluded_removed(self):
        a = assess(bounty(body="Funded. USDT on TRC20. No KYC. "
                               "Residents of Iran are not eligible."), IR)
        self.assertEqual(a.verdict, "ineligible")
        self.assertIn("country_excluded", a.reasons)

    def test_paypal_unreceivable_for_iran(self):
        a = assess(bounty(body="Confirmed bounty, paid via PayPal."), IR)
        self.assertEqual(a.verdict, "ineligible")
        self.assertIn("payment_unreceivable:paypal", a.reasons)

    def test_kyc_required_without_kyc_ineligible(self):
        a = assess(bounty(body="Funded. USDC on Solana. KYC required."), IR)
        self.assertEqual(a.verdict, "ineligible")
        self.assertIn("kyc_required_unavailable", a.reasons)

    def test_unknown_payment_never_eligible(self):
        a = assess(bounty(), IR)  # title amount only, nothing confirmed
        self.assertEqual(a.verdict, "conditional")
        self.assertLessEqual(a.score, 59)

    def test_expired_listing_ineligible(self):
        a = assess(bounty(kind="listing", link="https://x.example/1",
                          deadline="2020-01-01T00:00:00Z", **FUNDED_USDT), IR)
        self.assertEqual(a.verdict, "ineligible")
        self.assertIn("expired", a.reasons)

    def test_prior_claim_and_no_track_record_warn(self):
        a = assess(bounty(claims=1, attempts=3), IR)
        self.assertIn("prior_claim", a.warnings)
        self.assertIn("payer_no_track_record", a.warnings)

    def test_below_min_withdrawal_capped(self):
        a = assess(bounty(amount_usd=25.0, body=(
            "Funded. USDT on TRC20. No KYC. Iran eligible. "
            "Minimum withdrawal $50.")), IR)
        self.assertEqual(a.verdict, "conditional")
        self.assertIn("below_min_withdrawal", a.reasons)


class TestScoringAndSkills(unittest.TestCase):
    def test_big_unconfirmed_never_outranks_small_verified(self):
        big = bounty(number=2, amount_usd=5000.0, title="[$5000] Rewrite core")
        small = bounty(number=3, amount_usd=50.0, **FUNDED_USDT)
        ranked = rank_personal([big, small], IR)
        self.assertIs(ranked[0][0], small)
        self.assertLessEqual(ranked[1][1].score, 59)

    def test_skill_match_and_filter(self):
        py = bounty(title="OCR pipeline for PDF invoices", language="Python")
        rust = bounty(number=4, title="Rust compiler plugin", language="Rust")
        self.assertIn("ocr", matched_skills(py, IR.skills))
        self.assertIn("python", matched_skills(py, IR.skills))
        self.assertEqual(filter_by_skills([py, rust], IR.skills), [py])

    def test_merge_dedupes_and_keeps_payment_facts(self):
        a = bounty(sources=["labeled"])
        b = bounty(sources=["algora"], payment_asset="USDT",
                   payment_network="TRC20", evidence_level="funded")
        a.merge(b)
        self.assertEqual(sorted(a.sources), ["algora", "labeled"])
        self.assertEqual((a.payment_asset, a.payment_network, a.evidence_level),
                         ("USDT", "TRC20", "funded"))


if __name__ == "__main__":
    unittest.main()
