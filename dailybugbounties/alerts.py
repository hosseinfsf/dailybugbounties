"""Personal dashboard + Telegram alert preparation.

Nothing is sent by default: :func:`prepare_alert` writes the exact message
that *would* be sent and only marks opportunities as alerted when the caller
confirms delivery. Sending needs ``TELEGRAM_BOT_TOKEN`` and
``TELEGRAM_CHAT_ID`` in the environment — never in code, never in the repo.
"""

import html
import json
import os
import urllib.request
from pathlib import Path
from typing import Iterable, List, Tuple

from .models import Bounty, safe_url

VERDICT_FA = {"eligible": "✅ واجد شرایط", "conditional": "⚠️ مشروط",
              "ineligible": "⛔ نامناسب"}


def _line(b: Bounty, a) -> str:
    pay = a.payment
    route = "/".join(x for x in (pay.asset, pay.network) if x) or pay.method
    return (f"{VERDICT_FA.get(a.verdict, a.verdict)} · ${b.amount_usd:,.0f} · "
            f"امتیاز {a.score:.0f} · {route}\n{b.title}\n{b.url}")


def telegram_text(ranked: List[Tuple[Bounty, object]], top_n: int = 5) -> str:
    """Top actionable (eligible/conditional) opportunities as one message."""
    actionable = [(b, a) for b, a in ranked if a.verdict != "ineligible"][:top_n]
    if not actionable:
        return "🎯 DailyBounty: امروز فرصت قابل اقدامی نیست؛ هیچ مورد تأییدشده‌ای پیدا نشد."
    lines = ["🎯 فرصت‌های برتر DailyBounty (نامعلوم‌ها قطعی حساب نشده‌اند):", ""]
    lines += [_line(b, a) + "\n" for b, a in actionable]
    return "\n".join(lines).strip()


def new_alerts(ranked, alerted: dict, top_n: int = 5):
    """Actionable items not alerted before at this verdict/score band."""
    fresh = []
    for b, a in ranked:
        if a.verdict == "ineligible":
            continue
        stamp = f"{a.verdict}:{int(a.score // 10)}"
        if alerted.get(b.key) != stamp:
            fresh.append((b, a, stamp))
        if len(fresh) >= top_n:
            break
    return fresh


def prepare_alert(root: Path, ranked, top_n: int = 5) -> dict:
    """Write data/telegram-alert.txt (dry-run) and return what is new.

    The alerted-state file is only advanced by :func:`mark_alerted`, after a
    real send succeeds, so a dry run never suppresses a future alert.
    """
    state_path = root / "data" / "alerted.json"
    alerted = json.loads(state_path.read_text()) if state_path.exists() else {}
    fresh = new_alerts(ranked, alerted, top_n)
    text = telegram_text([(b, a) for b, a, _ in fresh], top_n) if fresh else ""
    (root / "data").mkdir(parents=True, exist_ok=True)
    (root / "data" / "telegram-alert.txt").write_text(text)
    return {"fresh": fresh, "text": text, "alerted": alerted}


def mark_alerted(root: Path, prepared: dict) -> None:
    alerted = dict(prepared["alerted"])
    for b, _a, stamp in prepared["fresh"]:
        alerted[b.key] = stamp
    (root / "data" / "alerted.json").write_text(
        json.dumps(alerted, indent=1, sort_keys=True))


def send_telegram(text: str, token: str = None, chat_id: str = None) -> bool:
    """Send via Bot API. Credentials come from the environment only."""
    token = token or os.getenv("TELEGRAM_BOT_TOKEN")
    chat_id = chat_id or os.getenv("TELEGRAM_CHAT_ID")
    if not token or not chat_id or not text:
        return False
    req = urllib.request.Request(
        f"https://api.telegram.org/bot{token}/sendMessage",
        data=json.dumps({"chat_id": chat_id, "text": text,
                         "disable_web_page_preview": True}).encode(),
        headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=30) as r:
        return bool(json.loads(r.read().decode()).get("ok"))


def dashboard_html(ranked, generated_at: str = "") -> str:
    """Self-contained RTL dashboard: filter by verdict/skill, star to save.

    Saved (starred) keys persist in the browser's localStorage only.
    """
    rows = []
    for b, a in ranked:
        url = safe_url(b.url) or "#"
        rows.append(
            "<tr data-verdict='{v}' data-skills='{s}' data-key='{k}'>"
            "<td><button class='star' aria-label='ذخیره'>☆</button></td>"
            "<td>{verdict}</td><td>{score:.0f}</td><td>${amount:,.0f}</td>"
            "<td><a href='{url}' rel='noopener'>{title}</a><br><small>{repo}</small></td>"
            "<td>{route}</td><td>{skills}</td><td><small>{reasons}</small></td></tr>".format(
                v=html.escape(a.verdict), s=html.escape(" ".join(a.skills_matched)),
                k=html.escape(b.key, quote=True),
                verdict=html.escape(VERDICT_FA.get(a.verdict, a.verdict)),
                score=a.score, amount=b.amount_usd or 0,
                url=html.escape(url, quote=True), title=html.escape(b.title or ""),
                repo=html.escape(b.full_repo),
                route=html.escape("/".join(
                    x for x in (a.payment.asset, a.payment.network) if x)
                    or a.payment.method),
                skills=html.escape("، ".join(a.skills_matched)),
                reasons=html.escape("؛ ".join(a.reasons + a.warnings))))
    counts = {v: sum(1 for _b, a in ranked if a.verdict == v)
              for v in ("eligible", "conditional", "ineligible")}
    return """<!doctype html><html lang="fa" dir="rtl"><meta charset="utf-8">
<title>DailyBounty Intelligence</title>
<style>body{{font-family:system-ui;background:#0b1220;color:#e8eef7;margin:2rem}}
table{{border-collapse:collapse;width:100%}}td,th{{padding:.45rem;border-bottom:1px solid #26334d;text-align:right}}
a{{color:#7dd3fc}}select,input{{margin:.3rem;padding:.35rem}}.star{{background:none;border:0;color:#fbbf24;font-size:1.1rem;cursor:pointer}}</style>
<h1>🎯 DailyBounty Intelligence</h1>
<p>✅ واجد شرایط: {eligible} · ⚠️ مشروط: {conditional} · ⛔ نامناسب: {ineligible}
<br><small>{generated} — نامعلوم‌ها قطعی حساب نشده‌اند؛ قبل از شروع، تأیید کتبی maintainer و مسیر پرداخت لازم است.</small></p>
<label>وضعیت <select id="v"><option value="">همه</option><option>eligible</option>
<option>conditional</option><option>ineligible</option></select></label>
<label>جستجو <input id="q" placeholder="مهارت یا عنوان"></label>
<label><input type="checkbox" id="saved"> فقط ذخیره‌شده‌ها</label>
<table><thead><tr><th></th><th>وضعیت</th><th>امتیاز</th><th>مبلغ</th><th>فرصت</th>
<th>پرداخت</th><th>مهارت</th><th>دلایل/هشدار</th></tr></thead><tbody>
{rows}
</tbody></table>
<script>
const saved=new Set(JSON.parse(localStorage.getItem('dbi-saved')||'[]'));
function paint(){{document.querySelectorAll('tr[data-key]').forEach(tr=>{{
 const on=saved.has(tr.dataset.key);tr.querySelector('.star').textContent=on?'★':'☆';
 const v=document.getElementById('v').value,q=document.getElementById('q').value.toLowerCase();
 tr.style.display=(!v||tr.dataset.verdict===v)&&(!q||tr.textContent.toLowerCase().includes(q))
  &&(!document.getElementById('saved').checked||on)?'':'none';}});}}
document.querySelectorAll('.star').forEach(btn=>btn.onclick=()=>{{
 const k=btn.closest('tr').dataset.key;saved.has(k)?saved.delete(k):saved.add(k);
 localStorage.setItem('dbi-saved',JSON.stringify([...saved]));paint();}});
['v','q','saved'].forEach(id=>document.getElementById(id).oninput=paint);paint();
</script></html>""".format(rows="\n".join(rows), generated=html.escape(generated_at),
                          **counts)
