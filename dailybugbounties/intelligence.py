"""DailyBounty Intelligence: personal eligibility, payment and ranking layer.

The base feed answers "is this a real-looking bounty?". This layer answers
the stricter question for one specific person: "can *I* actually do this,
get accepted, and receive the money?"  Unknowns are never upgraded to
facts: an unconfirmed payment route caps the verdict at ``conditional``
and the score below any fully verified opportunity.
"""

import re
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from typing import Iterable, List, Optional, Sequence

from .models import Bounty

# ---------------------------------------------------------------- profile

# Payment rails an Iran-resident profile cannot reliably receive on.
# This is a profile default, not a legal claim about the platforms.
IR_UNRECEIVABLE = {"paypal", "stripe", "wise", "upwork", "bank"}

SKILL_SYNONYMS = {
    "python": ("python", "pytest", "fastapi", "django", "flask"),
    "telegram": ("telegram", "telethon", "aiogram", "bot api"),
    "ocr": ("ocr", "tesseract", "pdf", "document extraction", "invoice"),
    "qa": ("qa", "testing", "test automation", "playwright", "selenium"),
    "windows": ("windows", "win32", "powershell", "desktop app"),
    "typescript": ("typescript", "javascript", "node.js", "react"),
    "ai": ("llm", "openai", "machine learning", "ai agent", "mcp"),
    "automation": ("automation", "workflow", "integration", "webhook", "api"),
}


@dataclass
class Profile:
    country: str = "IR"                      # ISO-3166 alpha-2, upper case
    skills: Sequence[str] = ("python", "telegram", "ocr", "qa", "windows")
    accepted_assets: Sequence[str] = ("USDT", "USDC")
    accepted_networks: Sequence[str] = ("TRC20", "BEP20", "SOLANA", "BASE", "POLYGON")
    kyc_available: bool = False              # can pass identity checks
    unreceivable: Optional[Sequence[str]] = None  # default depends on country

    def blocked_rails(self):
        if self.unreceivable is not None:
            return {r.lower() for r in self.unreceivable}
        return IR_UNRECEIVABLE if self.country.upper() == "IR" else set()


# ---------------------------------------------------------------- payment

@dataclass
class PaymentInfo:
    method: str = "unknown"        # crypto/paypal/stripe/wise/upwork/bank/platform/maintainer/unknown
    asset: Optional[str] = None    # USDT / USDC / USD
    network: Optional[str] = None  # TRC20 / SOLANA / ETHEREUM / BASE / POLYGON / BEP20
    kyc: Optional[bool] = None     # True required, False explicitly not, None unknown
    min_withdrawal_usd: Optional[float] = None
    direct: bool = False           # paid straight to the contributor's wallet
    evidence: str = "unknown"      # funded / confirmed / proposed / title_only / unknown


_NETWORKS = [
    (r"\btrc[-\s]?20\b|\btron\b", "TRC20"),
    (r"\bbep[-\s]?20\b|\bbnb chain\b|\bbsc\b", "BEP20"),
    (r"\bsolana\b|\bspl\b", "SOLANA"),
    (r"\bbase\b(?!\s*(?:url|case|branch))", "BASE"),
    (r"\bpolygon\b|\bmatic\b", "POLYGON"),
    (r"\berc[-\s]?20\b|\bethereum\b", "ETHEREUM"),
]
_RAILS = [
    (r"\bpaypal\b", "paypal"),
    (r"\bstripe\b", "stripe"),
    (r"\bwise\b", "wise"),
    (r"\bupwork\b", "upwork"),
    (r"\bbank transfer\b|\bwire transfer\b|\biban\b", "bank"),
]
_PLATFORM_SOURCES = {"algora", "issuehunt", "opire", "superteam", "devpool", "taskbounty"}


def _text(b: Bounty) -> str:
    return " ".join([b.title or "", b.body or "", " ".join(b.labels or [])])


def extract_payment(b: Bounty) -> PaymentInfo:
    """Best-effort, evidence-graded payment facts. Explicit model fields win."""
    text = _text(b)
    low = text.lower()
    info = PaymentInfo()

    # Asset / network from explicit fields, then text.
    info.asset = (getattr(b, "payment_asset", None) or "").upper() or None
    if not info.asset:
        m = re.search(r"\b(usdt|usdc)\b", low)
        info.asset = m.group(1).upper() if m else None
    info.network = (getattr(b, "payment_network", None) or "").upper() or None
    if not info.network:
        for pat, name in _NETWORKS:
            if re.search(pat, low):
                info.network = name
                break

    # Method.
    payout = (b.payout or "").lower()
    if info.asset or payout == "crypto" or re.search(r"\bcrypto\b|\bon[-\s]?chain\b", low):
        info.method = "crypto"
    else:
        for pat, name in _RAILS:
            if re.search(pat, low) or payout == name:
                info.method = name
                break
        else:
            if payout in _PLATFORM_SOURCES or _PLATFORM_SOURCES & set(b.sources or []):
                info.method = "platform"
            elif payout and payout != "maintainer":
                info.method = payout
            elif payout == "maintainer":
                info.method = "maintainer"
    info.direct = info.method == "crypto" and bool(
        re.search(r"direct(?:ly)? to (?:your|the) wallet|wallet address", low))

    # KYC: explicit statements only; silence stays unknown.
    if b.kyc is not None:
        info.kyc = b.kyc
    elif re.search(r"\bkyc\b[^.]{0,40}\b(required|mandatory|needed)\b|identity verification (?:is )?required", low):
        info.kyc = True
    elif re.search(r"\bno kyc\b|\bwithout kyc\b|kyc (?:is )?not required", low):
        info.kyc = False

    # Minimum withdrawal, e.g. "minimum withdrawal $50" / "min payout of 100 USD".
    m = re.search(r"min(?:imum)?\s+(?:withdrawal|payout|cashout)[^$\d]{0,20}\$?\s*([\d,]+(?:\.\d+)?)", low)
    if m:
        info.min_withdrawal_usd = float(m.group(1).replace(",", ""))
    elif getattr(b, "min_withdrawal_usd", None):
        info.min_withdrawal_usd = b.min_withdrawal_usd

    # Evidence grade: how real is the money?
    explicit = getattr(b, "evidence_level", None)
    if explicit:
        info.evidence = explicit
    elif _PLATFORM_SOURCES & set(b.sources or []) or re.search(r"\bfunded\b", low):
        info.evidence = "funded"
    elif re.search(r"maintainer (?:has )?confirmed|bounty (?:is )?confirmed|confirmed bounty|"
                   r"will pay \$|payment (?:is )?guaranteed", low):
        info.evidence = "confirmed"
    elif re.search(r"\bpropos(?:e|ing|al)\b|\bsuggest(?:ing|ion)?\b[^.]{0,30}\$|"
                   r"would (?:you|the maintainer) (?:accept|consider)", low):
        info.evidence = "proposed"
    elif re.search(r"\$\s*\d|bounty", (b.title or "").lower()):
        info.evidence = "title_only"
    return info


# ---------------------------------------------------------------- geography

_COUNTRY_NAMES = {"IR": ("iran", "iranian"), "US": ("united states", "usa", "u.s."),
                  "CU": ("cuba",), "KP": ("north korea",), "SY": ("syria",),
                  "RU": ("russia", "russian"), "BY": ("belarus",)}


def country_status(b: Bounty, country: str) -> str:
    """'allowed' / 'excluded' / 'unknown' for the profile country."""
    code = country.upper()
    if code in [c.upper() for c in getattr(b, "countries_excluded", []) or []]:
        return "excluded"
    if code in [c.upper() for c in getattr(b, "countries_allowed", []) or []]:
        return "allowed"
    names = _COUNTRY_NAMES.get(code, (code.lower(),))
    low = _text(b).lower()
    for name in names:
        if re.search(rf"\b{re.escape(name)}\b[^.]{{0,60}}\b(not eligible|ineligible|excluded|"
                     rf"cannot participate|prohibited|restricted|sanctioned)\b", low) or \
           re.search(rf"\b(excluding|except|not available (?:in|to)|residents of)\b[^.]{{0,40}}"
                     rf"\b{re.escape(name)}\b", low) or \
           re.search(r"sanctioned countr", low) and code in ("IR", "CU", "KP", "SY", "RU", "BY"):
            return "excluded"
        if re.search(rf"\b{re.escape(name)}\b[^.]{{0,60}}\b(eligible|welcome|can participate|allowed)\b", low):
            return "allowed"
    return "unknown"


# ---------------------------------------------------------------- skills

def matched_skills(b: Bounty, skills: Sequence[str]) -> List[str]:
    hay = " ".join([_text(b), b.language or "", " ".join(b.languages or [])]).lower()
    out = []
    for skill in skills:
        terms = SKILL_SYNONYMS.get(skill.lower(), (skill.lower(),))
        if any(re.search(rf"\b{re.escape(t)}\b", hay) for t in terms):
            out.append(skill.lower())
    return out


def filter_by_skills(items: Iterable[Bounty], skills: Sequence[str],
                     min_matches: int = 1) -> List[Bounty]:
    if not skills:
        return list(items)
    return [b for b in items if len(matched_skills(b, skills)) >= min_matches]


# ---------------------------------------------------------------- assessment

@dataclass
class Assessment:
    verdict: str                     # eligible / conditional / ineligible
    score: float                     # 0..100 (ease 35 + speed 30 + liquidity 35)
    ease: float
    speed: float
    liquidity: float
    payment: PaymentInfo
    country: str                     # allowed / excluded / unknown
    skills_matched: List[str] = field(default_factory=list)
    reasons: List[str] = field(default_factory=list)    # hard blockers / caps
    warnings: List[str] = field(default_factory=list)   # soft risks

    def to_dict(self) -> dict:
        return asdict(self)


def _expired(b: Bounty) -> bool:
    if not b.deadline:
        return False
    return b.deadline[:19] < datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S")


def assess(b: Bounty, profile: Optional[Profile] = None) -> Assessment:
    profile = profile or Profile()
    pay = extract_payment(b)
    country = country_status(b, profile.country)
    skills = matched_skills(b, profile.skills)
    reasons: List[str] = []
    warnings: List[str] = []
    hard = False      # ineligible
    capped = False    # at best conditional

    # --- hard gates ---------------------------------------------------
    if b.state and b.state != "OPEN":
        hard = True; reasons.append("issue_closed")
    if _expired(b):
        hard = True; reasons.append("expired")
    if b.assignees:
        hard = True; reasons.append("already_assigned")
    if country == "excluded":
        hard = True; reasons.append("country_excluded")
    if pay.method in profile.blocked_rails():
        hard = True; reasons.append(f"payment_unreceivable:{pay.method}")
    if pay.kyc is True and not profile.kyc_available:
        hard = True; reasons.append("kyc_required_unavailable")
    if not b.amount_usd:
        hard = True; reasons.append("no_amount")

    # --- caps: unknowns never become eligible -------------------------
    if country == "unknown":
        capped = True; reasons.append("country_eligibility_unconfirmed")
    if pay.evidence in ("proposed", "title_only", "unknown"):
        capped = True; reasons.append(f"payment_evidence:{pay.evidence}")
    if pay.method in ("unknown", "maintainer"):
        capped = True; reasons.append("payment_method_unconfirmed")
    if pay.method == "crypto":
        if pay.asset and pay.asset not in [a.upper() for a in profile.accepted_assets]:
            capped = True; reasons.append(f"asset_not_accepted:{pay.asset}")
        if not pay.network:
            capped = True; reasons.append("network_unconfirmed")
        elif pay.network not in [n.upper() for n in profile.accepted_networks]:
            capped = True; reasons.append(f"network_not_accepted:{pay.network}")
    if pay.kyc is None and pay.method != "crypto":
        capped = True; reasons.append("kyc_unknown")
    if pay.min_withdrawal_usd and b.amount_usd and pay.min_withdrawal_usd > b.amount_usd:
        capped = True; reasons.append("below_min_withdrawal")

    # --- soft warnings --------------------------------------------------
    if b.claims:
        warnings.append("prior_claim")
    if getattr(b, "attempts_truncated", False):
        warnings.append("competition_partially_scanned")
    if b.crowded or (b.open_prs + b.attempts) >= 10:
        warnings.append("crowded")
    elif b.attempts or b.open_prs:
        warnings.append("competition_started")
    if not b.verified_payer and not b.paid_before:
        warnings.append("payer_no_track_record")
    if profile.skills and not skills:
        warnings.append("no_skill_match")

    # --- scoring --------------------------------------------------------
    amount = b.amount_usd or 0
    ease = 12.0
    if amount and amount <= 100:
        ease += 10
    elif amount <= 250:
        ease += 7
    elif amount <= 1000:
        ease += 4
    ease += min(8, 4 * len(skills))
    if any("good first issue" in (l or "").lower() for l in b.labels or []):
        ease += 3
    ease -= min(12, 2 * (b.attempts + b.claims) + 3 * b.open_prs)
    if b.crowded:
        ease -= 6
    ease = max(0.0, min(35.0, ease))

    speed = 6.0
    if b.verified_payer:
        speed += 10
    elif b.paid_before:
        speed += min(8, 2 * b.paid_before)
    if pay.evidence == "funded":
        speed += 8
    elif pay.evidence == "confirmed":
        speed += 5
    if b.crowded or b.claims:
        speed -= 6
    speed = max(0.0, min(30.0, speed))

    liquidity = 0.0
    if pay.method == "crypto" and pay.asset in [a.upper() for a in profile.accepted_assets]:
        liquidity += 15
        if pay.network in [n.upper() for n in profile.accepted_networks]:
            liquidity += 10
        elif pay.network:
            liquidity += 2
    elif pay.method == "platform":
        liquidity += 8
    elif pay.method not in ("unknown", "maintainer"):
        liquidity += 4
    if pay.evidence == "funded":
        liquidity += 7
    elif pay.evidence == "confirmed":
        liquidity += 5
    if pay.kyc is False:
        liquidity += 3
    if pay.min_withdrawal_usd and amount and pay.min_withdrawal_usd > amount:
        liquidity -= 8
    liquidity = max(0.0, min(35.0, liquidity))

    score = ease + speed + liquidity
    if hard:
        verdict, score = "ineligible", 0.0
    elif capped:
        verdict, score = "conditional", min(score, 59.0)
    else:
        verdict = "eligible"
    return Assessment(verdict, round(score, 1), round(ease, 1), round(speed, 1),
                      round(liquidity, 1), pay, country, skills, reasons, warnings)


def rank_personal(items: Iterable[Bounty], profile: Optional[Profile] = None,
                  require_skill: bool = False) -> List:
    """[(bounty, assessment)] best first; ineligible sink to the bottom."""
    profile = profile or Profile()
    pairs = [(b, assess(b, profile)) for b in items]
    if require_skill and profile.skills:
        pairs = [p for p in pairs if p[1].skills_matched]
    order = {"eligible": 0, "conditional": 1, "ineligible": 2}
    pairs.sort(key=lambda p: (order[p[1].verdict], -p[1].score,
                              -(p[0].amount_usd or 0)))
    return pairs
