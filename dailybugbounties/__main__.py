"""python -m dailybugbounties [--root .] [--sources algora,issuehunt,opire,labeled]"""

import argparse
import json
import logging
import os
import sys
from datetime import datetime, timezone
from pathlib import Path

from . import alerts, enrich, health, intelligence, payers, pipeline, render
from .github import GitHub
from .sources import devpool, github_search, opire, security, superteam, taskbounty

ALL = ["algora", "issuehunt", "opire", "expensify", "devpool", "taskbounty", "labeled", "title", "superteam"]


def main(argv=None) -> int:
    p = argparse.ArgumentParser(prog="dailybugbounties")
    p.add_argument("--root", default=".", help="repo root to write data/, docs/, README.md")
    p.add_argument("--sources", default=",".join(ALL))
    p.add_argument("--site-url", default=os.getenv("BB_SITE_URL", "https://github.com/krishi-shah/dailybugbounties"))
    p.add_argument("--no-security", dest="security", action="store_false",
                   help="skip security bug bounty programs and audit contests")
    p.add_argument("--no-payers", dest="payers", action="store_false",
                   help="skip the search for repos that have paid bounties before")
    p.add_argument("--personal", action="store_true",
                   help="also write data/personal.json ranked for one profile "
                        "(eligibility/payment/KYC/score); feed output is unchanged")
    p.add_argument("--allow-partial", action="store_true",
                   help="publish even if a source failed (default: keep the "
                        "previous feed and only write data/source-health.json)")
    p.add_argument("--telegram-alert", action="store_true",
                   help="with --personal, actually send the prepared alert "
                        "(needs TELEGRAM_BOT_TOKEN + TELEGRAM_CHAT_ID env); "
                        "without it the message is only written to "
                        "data/telegram-alert.txt")
    p.add_argument("--country", default=os.getenv("BB_COUNTRY", "IR"))
    p.add_argument("--skills", default=os.getenv("BB_SKILLS", "python,telegram,ocr,qa,windows"))
    p.add_argument("-v", "--verbose", action="store_true")
    a = p.parse_args(argv)
    logging.basicConfig(level=logging.DEBUG if a.verbose else logging.INFO,
                        format="%(levelname)s %(name)s: %(message)s")
    log = logging.getLogger("dailybugbounties")

    root = Path(a.root)
    gh = GitHub()
    wanted = [s.strip() for s in a.sources.split(",") if s.strip()]

    fetchers = {
        "opire": opire.fetch,
        "superteam": superteam.fetch,
        "devpool": lambda: devpool.fetch(gh),
        "taskbounty": taskbounty.fetch,
    }
    report = health.HealthReport()
    groups = []
    for s in wanted:
        if s in fetchers:
            groups.append(health.run_source(report, s, fetchers[s]))
        elif s in github_search.AMOUNT_ORDER:
            groups.append(health.run_source(
                report, s, lambda s=s: github_search.fetch(gh, s)))
        else:
            log.error("unknown source %s", s)
            report.sources.append(health.SourceHealth(
                s, ok=False, error="unknown source"))

    merged = pipeline.merge_all(groups)
    blocklist = pipeline.load_blocklist(root / "blocklist.txt")
    # Only spend API calls on issues that could make the list. Algora amounts
    # arrive during enrichment, so those always go through.
    merged = {k: b for k, b in merged.items()
              if not pipeline.blocked(b, blocklist)
              and (not b.is_issue or "algora" in b.sources or (b.amount_usd and b.amount_usd >= pipeline.config.MIN_AMOUNT))}
    log.info("%d unique issues worth checking", len(merged))
    enrich_stats = enrich.enrich(gh, merged)
    items, _ = pipeline.select(merged, gh.authed, blocklist)

    (root / "data").mkdir(parents=True, exist_ok=True)
    health_doc = report.to_dict()
    health_doc["enrich"] = enrich_stats
    (root / "data" / "source-health.json").write_text(
        json.dumps(health_doc, indent=1, ensure_ascii=False))
    if report.partial and not a.allow_partial:
        # A partial feed must not silently replace a complete one.
        log.error("sources failed (%s); keeping previous feed "
                  "(--allow-partial to publish anyway)", ", ".join(report.failed))
        return 1

    if not items:
        # Never overwrite a good feed with an empty one because of an outage.
        log.error("no bounties survived; leaving the existing feed untouched")
        return 1

    now = datetime.now(timezone.utc)
    payers_path = root / "data" / "payers.json"
    history = payers.load(payers_path)
    if a.payers:
        history = payers.merge_history(history, payers.collect_payers(gh), now.date().isoformat())
        payers_path.parent.mkdir(exist_ok=True)
        payers.save(payers_path, history)
    payers.apply(items, history)
    log.info("%d bounties from verified payers", sum(b.verified_payer for b in items))
    seen_path = root / "data" / "seen.json"
    seen = json.loads(seen_path.read_text()) if seen_path.exists() else {}
    seen = pipeline.stamp_first_seen(items, seen, now.date().isoformat())
    items.sort(key=pipeline.latest_key, reverse=True)  # newest first everywhere
    seen_path.parent.mkdir(exist_ok=True)
    seen_path.write_text(json.dumps(seen, indent=0, sort_keys=True))

    if a.personal:
        profile = intelligence.Profile(
            country=a.country,
            skills=[s.strip() for s in a.skills.split(",") if s.strip()])
        ranked = intelligence.rank_personal(items, profile)
        personal = [{"bounty": b.to_public(), "assessment": s.to_dict()}
                    for b, s in ranked]
        (root / "data").mkdir(parents=True, exist_ok=True)
        (root / "data" / "personal.json").write_text(
            json.dumps(personal, indent=1, ensure_ascii=False))
        log.info("personal ranking: %s", {
            v: sum(1 for _, s in ranked if s.verdict == v)
            for v in ("eligible", "conditional", "ineligible")})
        (root / "docs").mkdir(parents=True, exist_ok=True)
        (root / "docs" / "personal.html").write_text(alerts.dashboard_html(
            ranked, now.isoformat(timespec="seconds")))
        prepared = alerts.prepare_alert(root, ranked)
        log.info("telegram alert prepared: %d new (dry-run unless "
                 "--telegram-alert)", len(prepared["fresh"]))
        if a.telegram_alert and prepared["text"]:
            if alerts.send_telegram(prepared["text"]):
                alerts.mark_alerted(root, prepared)
                log.info("telegram alert sent")
            else:
                log.error("telegram alert NOT sent (missing env or API "
                          "rejected); state not advanced")

    sec = security.select(health.run_source(report, "security", security.fetch)) \
        if a.security else []
    log.info("%d live security bounties", len(sec))
    payload = render.write_all(root, items, now, a.site_url, sec)
    log.info("wrote %d bounties worth $%s", payload["count"], f"{payload['total_usd']:,.0f}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
