"""Fair Work Ombudsman (fairwork.gov.au) site profile.

Drupal site with a clean two-page simple_sitemap inventory (~2.8k URLs) and
server-rendered pages — the native HTTP lane end to end. What's site-specific:

  * Tier rules — /newsroom/ is the only high-churn section (NEWS); everything
    else is LIVING guidance that moves on the annual wage-review cycle
    (changes land July 1) plus ad-hoc policy updates.
  * Excludes — Drupal `/index.php/...` path aliases (duplicate clean URLs),
    the search interfaces robots.txt asks bots to avoid, and `/node/NNN`
    canonical duplicates.
  * Audience + section taxonomy — FWO's top-level segments map cleanly onto
    employee/employer lifecycle stages.
  * Dynamic patterns — AU-gov base plus FWO's per-page "Page reference No"
    footer, which rotates across template revisions without content change.
"""

from __future__ import annotations

import re
from urllib.parse import urlparse

from .augov import AUGovProfile, DEFAULT_EXCLUDES as _AUGOV_EXCLUDES
from .augov import DYNAMIC_PATTERNS as _AUGOV_DYNAMIC

DEFAULT_EXCLUDES: tuple[str, ...] = _AUGOV_EXCLUDES + (
    r"^/index\.php(/|$)",                      # Drupal path-alias duplicates
    r"^/node/\d+(/|$)",                        # canonical-URL duplicates
    r"^/newsroom/news-and-media-search(/|$)",  # search UI (robots-disallowed)
    r"^/tools-and-resources/library/search",   # search UI (robots-disallowed)
    r"^/entity-print/",                        # print renditions
)

_DYNAMIC_PATTERNS: tuple[re.Pattern[str], ...] = _AUGOV_DYNAMIC + (
    # FWO page footer: "Page reference No: 1234" rotates across template revs
    re.compile(r"(?i)\bPage\s+reference\s+No\s*:?\s*\d+\b"),
)

# FWO's top-level segments, in display order for INDEX.md.
_SECTION_ORDER: list[tuple[str, str, str]] = [
    ("pay-and-wages",         "pay",        "Pay and wages"),
    ("leave",                 "leave",      "Leave"),
    ("employment-conditions", "conditions", "Employment conditions"),
    ("starting-employment",   "starting",   "Starting employment"),
    ("ending-employment",     "ending",     "Ending employment"),
    ("workplace-problems",    "problems",   "Workplace problems"),
    ("find-help-for",         "sectors",    "Find help for (sectors)"),
    ("tools-and-resources",   "tools",      "Tools and resources"),
    ("about-us",              "about",      "About the FWO"),
    ("newsroom",              "news",       "Newsroom"),
]

_AUDIENCE_BY_SECTION: dict[str, str] = {seg: label for seg, label, _ in [
    (seg, label, heading) for seg, label, heading in _SECTION_ORDER
]}


class FairWorkProfile(AUGovProfile):
    name = "fairwork"
    primary_host = "www.fairwork.gov.au"

    @property
    def default_excludes(self) -> tuple[str, ...]:
        return DEFAULT_EXCLUDES

    @property
    def dynamic_patterns(self) -> tuple[re.Pattern[str], ...]:
        return _DYNAMIC_PATTERNS

    @property
    def section_order(self) -> list[tuple[str, str, str]]:
        return _SECTION_ORDER

    def classify_tier(self, url: str, current_year_start: int) -> str:
        path = urlparse(url).path
        if path.startswith("/newsroom/"):
            return "NEWS"
        return "LIVING"

    def audience(self, url: str) -> str:
        parts = [seg for seg in urlparse(url).path.split("/") if seg]
        if parts and parts[0].lower() in _AUDIENCE_BY_SECTION:
            return _AUDIENCE_BY_SECTION[parts[0].lower()]
        return super().audience(url)
