"""One GraphQL call per batch fills in state, stars, language, attempts and Algora amounts."""

import json
import logging
import re
from typing import Dict, List

from . import config
from .github import GitHub
from .models import Bounty
from .money import parse_amount

log = logging.getLogger(__name__)

ALGORA_BOT = re.compile(r"algora", re.I)
DEVPOOL_ROLE_WARNING = "> You must be a core team member, or an administrator to start this task"

PR_FIELD = "    closedByPullRequestsReferences(first: 10, includeClosedPrs: false) { totalCount }\n"

# Scan the first AND last 100 comments: early /attempt+/claim and recent
# competition both matter, and one page of 30 missed both on busy issues.
# Distinct node ids dedupe the overlap; if totalCount exceeds what was
# scanned the bounty is flagged attempts_truncated instead of looking quiet.
_COMMENT_NODES = "nodes { id author { login __typename } body }"
FIELDS = """
  stargazerCount isArchived primaryLanguage { name }
  issue(number: %%d) {
    state title createdAt updatedAt locked
    labels(first: 20) { nodes { name } }
    assignees(first: 5) { nodes { login } }
    comments(first: 100) { totalCount %s }
    comments_last: comments(last: 100) { totalCount %s }
%%s  }
""" % (_COMMENT_NODES, _COMMENT_NODES)


def build_query(batch: List[Bounty], with_prs: bool = True) -> str:
    parts = []
    for i, b in enumerate(batch):
        parts.append("i%d: repository(owner: %s, name: %s) {%s}" % (
            i, json.dumps(b.owner), json.dumps(b.repo), FIELDS % (b.number, PR_FIELD if with_prs else "")))
    return "query {\n" + "\n".join(parts) + "\n}"


def algora_amount(comments: List[dict]):
    for c in comments:
        login = ((c.get("author") or {}).get("login")) or ""
        if ALGORA_BOT.search(login):
            a = parse_amount(c.get("body"))
            if a:
                return a
    return None


def apply(b: Bounty, repo: dict) -> None:
    b.stars = repo.get("stargazerCount")
    b.archived = bool(repo.get("isArchived"))
    lang = (repo.get("primaryLanguage") or {}).get("name")
    if lang:
        b.language = lang
    issue = repo.get("issue")
    if not issue:
        b.state = "MISSING"
        return
    b.state = issue.get("state")
    b.locked = bool(issue.get("locked"))
    b.title = issue.get("title") or b.title
    b.created_at = issue.get("createdAt") or b.created_at
    b.updated_at = issue.get("updatedAt") or b.updated_at
    b.labels = sorted({n["name"] for n in (issue.get("labels") or {}).get("nodes", [])} | set(b.labels))
    comments = (issue.get("comments") or {})
    # Merge first+last pages, deduped by comment id (fall back to body+author
    # for fixtures/older payloads without ids).
    seen, nodes = set(), []
    for page in (comments, issue.get("comments_last") or {}):
        for c in page.get("nodes") or []:
            key = c.get("id") or ((c.get("author") or {}).get("login"), c.get("body"))
            if key not in seen:
                seen.add(key)
                nodes.append(c)
    b.comments = comments.get("totalCount", b.comments)
    b.comments_scanned = len(nodes)
    b.attempts_truncated = bool(b.comments and b.comments > len(nodes))
    b.open_prs = ((issue.get("closedByPullRequestsReferences") or {}).get("totalCount")) or 0
    b.assignees = [n["login"] for n in (issue.get("assignees") or {}).get("nodes", []) if n and n.get("login")]
    bodies = [(c.get("body") or "").strip().lower() for c in nodes]
    attempts = sum(1 for t in bodies if t.startswith("/attempt"))
    if "devpool" in b.sources:
        attempts += sum(1 for t in bodies if re.match(r"^/start(?:\s|$)", t))
        b.start_role_denied = any(
            (c.get("author") or {}).get("login") == "ubiquity-os"
            and c["author"].get("__typename") == "Bot"
            and DEVPOOL_ROLE_WARNING in (c.get("body") or "").splitlines()
            for c in nodes)
    b.attempts = max(b.attempts, attempts)
    b.claims = max(b.claims, sum(1 for t in bodies if t.startswith("/claim")))
    if "algora" in b.sources:
        a = algora_amount(nodes)
        if a:
            b.amount_usd = max(a, b.amount_usd or 0)


def _schema_error(resp: dict) -> bool:
    """True when the query itself was rejected, as opposed to one repo being missing."""
    return not resp.get("data") and any(
        "closedByPullRequestsReferences" in (e.get("message") or "") or e.get("extensions", {}).get("code") == "undefinedField"
        for e in resp.get("errors") or [])


def enrich(gh: GitHub, bounties: Dict[str, Bounty]) -> dict:
    """Enrich in place; return batch health so partial data is visible."""
    stats = {"authed": gh.authed, "issues": 0, "batches": 0, "failed_batches": 0}
    if not gh.authed:
        log.warning("no GITHUB_TOKEN: skipping enrichment (state, stars, Algora amounts)")
        return stats
    items = [b for b in bounties.values() if b.is_issue]  # listings live off GitHub
    stats["issues"] = len(items)
    with_prs = True
    for start in range(0, len(items), config.GRAPHQL_BATCH):
        stats["batches"] += 1
        batch = items[start:start + config.GRAPHQL_BATCH]
        try:
            resp = gh.graphql(build_query(batch, with_prs))
            if with_prs and _schema_error(resp):
                log.warning("open PR lookup not supported here; continuing without it")
                with_prs = False
                resp = gh.graphql(build_query(batch, with_prs))
        except Exception as e:
            stats["failed_batches"] += 1
            log.error("graphql batch %d failed: %s", start, e)
            continue
        data = resp.get("data") or {}
        for i, b in enumerate(batch):
            repo = data.get(f"i{i}")
            if repo is None:
                b.state = "MISSING"  # repo deleted, renamed or private
            else:
                apply(b, repo)
    log.info("enriched %d issues", len(items))
    return stats
