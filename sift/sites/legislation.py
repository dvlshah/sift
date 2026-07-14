"""Federal Register of Legislation (legislation.gov.au) site profile.

The FRL website is an Angular SPA — page URLs return a ~300 KB shell with no
act text, and www robots declares `Crawl-delay: 10`. The corpus is therefore
**API-enumerated**: `scripts/seed_frl.py` walks the official FRL OData API
(api.prod.legislation.gov.au — no robots restrictions) for every in-force Act
+ the Constitution, resolves each title's latest compilation date and EPUB
spine, and seeds the *server-rendered XHTML* documents the SPA itself fetches:

    /{titleId}/{date}/{date}/text/original/epub/OEBPS/document_N/document_N.html

Verified live (2026-07-14): these URLs serve the full act text as static
text/html (Privacy Act = 2.36 MB, one document; ITAA 1997 = 12 documents with
distinct content), open fine in a browser (citable), and carry no volatile
markup. `/latest/` aliases do NOT resolve for these deep paths (they return
the SPA shell), which is why seeded URLs embed the compilation date.

Freshness model: a dated compilation is immutable — change arrives as a *new*
compilation (new date, new URLs). The seeder stamps each URL's lastmod with
its compilation date, so re-seeding + lastmod gating makes refresh crawls
near-free; superseded URLs stop being seeded and age out. (v1 limitation:
diff_md pairs by URL, so cross-compilation diffs need the successor map —
deferred until the demo needs it.)
"""

from __future__ import annotations

import re
from typing import Optional
from urllib.parse import urlparse

from .augov import AUGovProfile

# Title IDs: C2004A03712 (Acts, C prefix), F2024L00001 (instruments, F prefix).
_TITLE_SEG = re.compile(r"^(?P<prefix>[CF])\d{4}[A-Z]?\d*", re.IGNORECASE)


class LegislationProfile(AUGovProfile):
    name = "legislation"
    primary_host = "www.legislation.gov.au"

    # Explicit API-enumerated seed — the generic AU-gov excludes are harmless
    # but pointless here; keep them for defense against stray seeds.

    def classify_tier(self, url: str, current_year_start: int) -> str:
        # Every seeded URL is the text of a CURRENT in-force compilation.
        # Dated URLs are immutable; refresh economics come from seeder-stamped
        # lastmod (unchanged lastmod -> SKIP), not tier churn. LIVING keeps
        # them within normal refresh windows without ATO-style year-freezing
        # (a "2026-06-04" compilation date is not an archival year marker).
        return "LIVING"

    def fy_years(self, url: str) -> list[str]:
        # Compilation dates in the path are version stamps, not FY markers.
        return []

    def audience(self, url: str) -> str:
        parts = [seg for seg in urlparse(url).path.split("/") if seg]
        if parts:
            m = _TITLE_SEG.match(parts[0])
            if m:
                return "acts" if m.group("prefix").upper() == "C" else "instruments"
        return super().audience(url)

    def parent_guide(self, url: str) -> Optional[str]:
        # Group a multi-document title's volumes under the title ID so the
        # agent surface presents one act as one guide.
        parts = [seg for seg in urlparse(url).path.split("/") if seg]
        if parts and _TITLE_SEG.match(parts[0]) and "OEBPS" in parts:
            return parts[0]
        return None
