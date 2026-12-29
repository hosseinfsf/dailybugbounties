"""Per-source health: one broken source must not kill or silently shrink the feed.

Every fetch runs through :func:`run_source`, which records ok/error, item
count and duration. The run summary is written to ``data/source-health.json``
so a partial feed is visible as partial instead of looking complete.
"""

import logging
import time
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from typing import Callable, List, Optional

log = logging.getLogger(__name__)


@dataclass
class SourceHealth:
    name: str
    ok: bool
    count: int = 0
    duration_s: float = 0.0
    error: Optional[str] = None      # exception class + message, truncated

    def to_dict(self) -> dict:
        return asdict(self)


@dataclass
class HealthReport:
    sources: List[SourceHealth] = field(default_factory=list)
    generated_at: str = ""

    @property
    def failed(self) -> List[str]:
        return [s.name for s in self.sources if not s.ok]

    @property
    def partial(self) -> bool:
        return bool(self.failed)

    def to_dict(self) -> dict:
        return {
            "generated_at": self.generated_at or
            datetime.now(timezone.utc).isoformat(timespec="seconds"),
            "partial": self.partial,
            "failed": self.failed,
            "sources": [s.to_dict() for s in self.sources],
        }


def run_source(report: HealthReport, name: str, fetch: Callable[[], list]) -> list:
    """Run one source fetch; on failure record it and return [] (never raise)."""
    started = time.monotonic()
    try:
        items = fetch() or []
    except Exception as e:  # source outage / schema drift / rate limit
        error = f"{type(e).__name__}: {e}"[:300]
        report.sources.append(SourceHealth(
            name, ok=False, duration_s=round(time.monotonic() - started, 3),
            error=error))
        log.error("source %s failed: %s", name, error)
        return []
    report.sources.append(SourceHealth(
        name, ok=True, count=len(items),
        duration_s=round(time.monotonic() - started, 3)))
    log.info("source %s: %d items", name, len(items))
    return items
