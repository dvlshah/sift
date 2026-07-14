#!/usr/bin/env python3
"""Enumerate the Federal Register of Legislation into a sift seed file.

Three phases (A/B fast on the open OData API; C throttled on www):

  A. Titles     — every in-force Act + the Constitution (id, name).
  B. Documents  — each title's LATEST Epub row -> compilation date + size.
  C. Spines     — titles whose epub exceeds --multi-doc-threshold bytes get
                  their EPUB TOC (document.ncx) fetched from www to count
                  document_N spine parts. Small epubs are single-document
                  (verified: 229 KB epub = 1 doc; 4.5 MB epub = 12 docs).

Output: --out seed JSON in sift's --from-json shape, one link per spine
document, lastmod = the compilation date (drives lastmod-gated refresh):

    {"links": [{"url": ".../C.../DATE/DATE/text/original/epub/OEBPS/
                document_1/document_1.html", "lastmod": "2026-06-04"}, ...]}

Run:  python scripts/seed_frl.py --out legislation-index/seed_urls.json
      (add --ncx-delay 10 to honor www's robots Crawl-delay wish; phase C
       prints its ETA before starting so the operator can abort)
"""

from __future__ import annotations

import argparse

import json
import sys
import time
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor, as_completed

# The FRL OData server rejects %24-encoded system-option names ("$filter" must
# stay literal) and '+'-encoded spaces. Hand-build: literal keys, %20 values,
# with OData punctuation (quotes/parens/commas) kept literal.
def _odata_query(params: dict) -> str:
    return "&".join(
        f"{k}={urllib.parse.quote(str(v), safe=chr(39) + '(),')}"
        for k, v in params.items()
    )

API = "https://api.prod.legislation.gov.au/v1"
WWW = "https://www.legislation.gov.au"
UA = "sift-engine-seeder/0.1 (+https://library.siftdex.com)"


def get_json(url: str, retries: int = 3) -> dict:
    for attempt in range(retries):
        try:
            req = urllib.request.Request(url, headers={"User-Agent": UA})
            with urllib.request.urlopen(req, timeout=45) as r:
                return json.load(r)
        except Exception as e:
            if attempt == retries - 1:
                raise RuntimeError(f"GET failed: {url}") from e
            time.sleep(2.0 * (attempt + 1))
    raise RuntimeError("unreachable")


def get_text(url: str, retries: int = 3) -> str:
    for attempt in range(retries):
        try:
            req = urllib.request.Request(url, headers={"User-Agent": UA})
            with urllib.request.urlopen(req, timeout=60) as r:
                return r.read().decode("utf-8", "replace")
        except Exception:
            if attempt == retries - 1:
                raise
            time.sleep(2.0 * (attempt + 1))
    raise RuntimeError("unreachable")


def phase_a_titles() -> list[dict]:
    """All in-force Acts + the Constitution."""
    flt = "(collection eq 'Act' and isInForce eq true) or collection eq 'Constitution'"
    out: list[dict] = []
    skip = 0
    page = 100  # the API 400s on $top > 100
    while True:
        q = _odata_query(
            {"$filter": flt, "$select": "id,name,collection", "$top": page, "$skip": skip}
        )
        batch = get_json(f"{API}/titles?{q}").get("value", [])
        out.extend(batch)
        if len(batch) < page:
            return out
        skip += page
        if skip % 1000 == 0:
            print(f"  titles: {len(out)}...", file=sys.stderr)


def phase_b_latest_epub(title_id: str) -> dict | None:
    """Latest Epub document row for a title -> {date, size}."""
    q = _odata_query({
        "$filter": f"titleId eq '{title_id}' and format eq 'Epub'",
        "$orderby": "start desc", "$top": 1, "$select": "start,sizeInBytes",
    })
    rows = get_json(f"{API}/Documents?{q}").get("value", [])
    if not rows:
        return None
    date = (rows[0].get("start") or "")[:10]
    return {"date": date, "size": rows[0].get("sizeInBytes") or 0} if date else None


def phase_c_spine_count(title_id: str, date: str) -> int:
    """Count document_N spine parts via the EPUB TOC on www."""
    ncx = get_text(f"{WWW}/{title_id}/{date}/{date}/text/original/epub/OEBPS/document.ncx")
    import re
    docs = set(re.findall(r"document_(\d+)", ncx))
    return max((int(d) for d in docs), default=1)


def doc_url(title_id: str, date: str, n: int) -> str:
    return (f"{WWW}/{title_id}/{date}/{date}/text/original/epub/"
            f"OEBPS/document_{n}/document_{n}.html")


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", required=True)
    ap.add_argument("--multi-doc-threshold", type=int, default=400_000,
                    help="epub bytes above which the spine TOC is checked (default 400k)")
    ap.add_argument("--ncx-delay", type=float, default=10.0,
                    help="seconds between www TOC fetches (robots Crawl-delay is 10)")
    ap.add_argument("--api-workers", type=int, default=8)
    ap.add_argument("--skip-ncx", action="store_true",
                    help="phase A+B only: emit document_1 for every title and "
                         "report the unresolved multi-doc tail without touching www")
    args = ap.parse_args()

    print("Phase A: enumerate in-force titles (API)...", file=sys.stderr)
    titles = phase_a_titles()
    print(f"  {len(titles)} titles", file=sys.stderr)

    print(f"Phase B: latest epub per title (API, {args.api_workers} workers)...",
          file=sys.stderr)
    meta: dict[str, dict] = {}
    missing: list[str] = []
    with ThreadPoolExecutor(max_workers=args.api_workers) as ex:
        futs = {ex.submit(phase_b_latest_epub, t["id"]): t["id"] for t in titles}
        for i, f in enumerate(as_completed(futs), 1):
            tid = futs[f]
            try:
                row = f.result()
            except Exception as e:
                print(f"  warn: {tid}: {e}", file=sys.stderr)
                row = None
            if row:
                meta[tid] = row
            else:
                missing.append(tid)
            if i % 500 == 0:
                print(f"  {i}/{len(titles)}", file=sys.stderr)

    tail = sorted(tid for tid, m in meta.items() if m["size"] > args.multi_doc_threshold)
    print(f"Phase B done: {len(meta)} with epubs, {len(missing)} without, "
          f"{len(tail)} above {args.multi_doc_threshold}B need TOC checks",
          file=sys.stderr)

    spine: dict[str, int] = {tid: 1 for tid in meta}
    if tail and not args.skip_ncx:
        eta_min = len(tail) * args.ncx_delay / 60
        print(f"Phase C: {len(tail)} TOC fetches from www at {args.ncx_delay}s "
              f"spacing (~{eta_min:.0f} min)...", file=sys.stderr)
        for i, tid in enumerate(tail, 1):
            try:
                spine[tid] = phase_c_spine_count(tid, meta[tid]["date"])
            except Exception as e:
                print(f"  warn: ncx {tid}: {e} (assuming 1)", file=sys.stderr)
            if i % 25 == 0:
                print(f"  ncx {i}/{len(tail)}", file=sys.stderr)
            if i < len(tail):
                time.sleep(args.ncx_delay)

    links = []
    for tid, m in sorted(meta.items()):
        for n in range(1, spine[tid] + 1):
            links.append({"url": doc_url(tid, m["date"], n), "lastmod": m["date"]})

    with open(args.out, "w") as f:
        json.dump({"links": links}, f, indent=0)

    summary = {
        "titles_inforce": len(titles),
        "titles_with_epub": len(meta),
        "titles_missing_epub": missing,
        "multi_doc_titles": {t: spine[t] for t in tail if spine.get(t, 1) > 1},
        "tail_unresolved": bool(args.skip_ncx and tail),
        "total_seed_urls": len(links),
    }
    with open(args.out + ".summary.json", "w") as f:
        json.dump(summary, f, indent=2)
    print(json.dumps({k: (v if not isinstance(v, dict) else len(v))
                      for k, v in summary.items()}, indent=2))


if __name__ == "__main__":
    main()
