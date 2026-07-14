"""Parallel + pipelined extract: equivalence, resume, dedupe, containment.

The invariants the pool must preserve (vs the old serial loop):
  * identical extract.log row SET (order may differ — commit joins by URL);
  * byte-identical md/meta artifacts;
  * resume skips URLs already logged;
  * one pathological doc -> one ok=False row, batch survives;
  * StreamingExtractor.submit + submit_backlog never double-extract a URL.

Pool tests use workers=2 with a spawn context (the production configuration),
so they exercise real cross-process pickling + per-worker profile init.
"""
from __future__ import annotations

import json
from pathlib import Path

from sift import paths
from sift.extract import StreamingExtractor, extract_all
from sift.fetch import FetchResult, sha256_hex, write_raw_blob
from sift.manifest import init_schema, now_utc, open_db

CRAWLER_V = "v-test"
# Fixed so the serial and pool corpora produce byte-identical frontmatter.
FETCHED_AT = "2026-07-14T00:00:00+00:00"


def _seed_blob(root: Path, url: str, body_seed: str) -> FetchResult:
    body = (
        "<html><body><h1>Doc %s</h1><p>" % body_seed
        + ("Body text %s. " % body_seed) * 60
        + "</p></body></html>"
    ).encode()
    rh = sha256_hex(body)
    write_raw_blob(root, rh, body)
    return FetchResult(
        url=url, decision="FETCH", status=200, etag=None, last_modified=None,
        raw_hash=rh, raw_bytes=len(body), fetched_at=FETCHED_AT, error=None,
    )


def _log_rows(el: Path) -> dict[str, dict]:
    rows = {}
    for line in el.read_text().splitlines():
        obj = json.loads(line)
        assert obj["url"] not in rows, f"duplicate log row for {obj['url']}"
        rows[obj["url"]] = obj
    return rows


def _md_tree(root: Path, run_id: str) -> dict[str, bytes]:
    base = paths.plan_path(root, run_id).parent / "md"
    if not base.exists():
        return {}
    return {
        str(p.relative_to(base)): p.read_bytes()
        for p in base.rglob("*") if p.is_file()
    }


def _config_for_workers(tmp_path: Path) -> str:
    """Explicit config for worker processes, so tests don't depend on
    whatever sift.toml happens to sit in the pytest CWD."""
    cfg = tmp_path / "worker-config.toml"
    cfg.write_text('[site]\nprofile = "sift.sites.ato:ATOProfile"\n')
    return str(cfg)


class TestPoolEquivalence:
    def test_pool_matches_serial_rows_and_artifacts(self, tmp_path):
        serial_root = tmp_path / "serial"
        pool_root = tmp_path / "pool"
        fetches_s, fetches_p = [], []
        for i in range(6):
            url = f"https://www.ato.gov.au/page-{i}"
            fetches_s.append(_seed_blob(serial_root, url, str(i)))
            fetches_p.append(_seed_blob(pool_root, url, str(i)))

        conn_s = open_db(paths.manifest_path(serial_root)); init_schema(conn_s)
        conn_p = open_db(paths.manifest_path(pool_root)); init_schema(conn_p)

        el_s = paths.extract_log_path(serial_root, "r")
        el_p = paths.extract_log_path(pool_root, "r")
        n_s = extract_all(fetches_s, root=serial_root, run_id="r", conn=conn_s,
                          crawler_version=CRAWLER_V, extract_log=el_s, workers=1)
        n_p = extract_all(fetches_p, root=pool_root, run_id="r", conn=conn_p,
                          crawler_version=CRAWLER_V, extract_log=el_p, workers=2,
                          worker_config_path=_config_for_workers(tmp_path))
        assert n_s == n_p == 6

        rows_s, rows_p = _log_rows(el_s), _log_rows(el_p)
        assert rows_s.keys() == rows_p.keys()
        for url in rows_s:
            # fetched_at rides through both; whole rows must agree.
            assert rows_s[url] == rows_p[url], f"row mismatch for {url}"
        assert all(r["ok"] for r in rows_p.values())

        tree_s, tree_p = _md_tree(serial_root, "r"), _md_tree(pool_root, "r")
        assert tree_s.keys() == tree_p.keys()
        for rel in tree_s:
            assert tree_s[rel] == tree_p[rel], f"artifact mismatch: {rel}"

    def test_pool_resumes_past_logged_urls(self, tmp_path):
        fetches = [
            _seed_blob(tmp_path, f"https://www.ato.gov.au/p{i}", str(i))
            for i in range(4)
        ]
        conn = open_db(paths.manifest_path(tmp_path)); init_schema(conn)
        el = paths.extract_log_path(tmp_path, "r")

        # First pass extracts half...
        n1 = extract_all(fetches[:2], root=tmp_path, run_id="r", conn=conn,
                         crawler_version=CRAWLER_V, extract_log=el, workers=1)
        assert n1 == 2
        # ...resumed pool pass sees all four, redoes only the missing two.
        n2 = extract_all(fetches, root=tmp_path, run_id="r", conn=conn,
                         crawler_version=CRAWLER_V, extract_log=el, workers=2,
                         worker_config_path=_config_for_workers(tmp_path))
        assert n2 == 2
        assert len(_log_rows(el)) == 4


class TestPoolContainment:
    def test_missing_blob_is_a_row_not_a_crash(self, tmp_path):
        fetches = [
            _seed_blob(tmp_path, f"https://www.ato.gov.au/ok{i}", str(i))
            for i in range(3)
        ]
        # A fetch entry whose blob vanished (points at a hash nobody wrote):
        # the worker's containment boundary must turn it into an ok=False row.
        fetches.insert(1, FetchResult(
            url="https://www.ato.gov.au/broken", decision="FETCH", status=200,
            etag=None, last_modified=None, raw_hash="0" * 64, raw_bytes=1,
            fetched_at=now_utc(), error=None,
        ))
        conn = open_db(paths.manifest_path(tmp_path)); init_schema(conn)
        el = paths.extract_log_path(tmp_path, "r")
        n = extract_all(fetches, root=tmp_path, run_id="r", conn=conn,
                        crawler_version=CRAWLER_V, extract_log=el, workers=2,
                        worker_config_path=_config_for_workers(tmp_path))
        assert n == 4
        rows = _log_rows(el)
        broken = rows.pop("https://www.ato.gov.au/broken")
        assert broken["ok"] is False
        assert broken["reason"].startswith("extract-error:")
        assert all(r["ok"] for r in rows.values())


class TestStreamingExtractor:
    def test_submit_then_backlog_never_double_extracts(self, tmp_path):
        fetches = [
            _seed_blob(tmp_path, f"https://www.ato.gov.au/s{i}", str(i))
            for i in range(5)
        ]
        conn = open_db(paths.manifest_path(tmp_path)); init_schema(conn)
        el = paths.extract_log_path(tmp_path, "r")
        fl = paths.fetch_log_path(tmp_path, "r")
        fl.parent.mkdir(parents=True, exist_ok=True)
        with fl.open("w") as f:  # the full log, as fetch would leave it
            for fr in fetches:
                f.write(fr.to_json_line())

        ex = StreamingExtractor(
            root=tmp_path, run_id="r", conn=conn, crawler_version=CRAWLER_V,
            extract_log=el, workers=2,
            worker_config_path=_config_for_workers(tmp_path),
        )
        # Simulate on_result for a prefix (as if fetch produced 3 live)...
        for fr in fetches[:3]:
            ex.submit(fr)
            ex.submit(fr)  # duplicate on_result must be a no-op
        # ...then the post-fetch sweep covers the rest (resume semantics).
        ex.submit_backlog(fl)
        assert ex.drain() == 5
        assert ex.drain() == 5  # idempotent
        assert len(_log_rows(el)) == 5

    def test_zero_submissions_is_a_clean_noop(self, tmp_path):
        conn = open_db(paths.manifest_path(tmp_path)); init_schema(conn)
        ex = StreamingExtractor(
            root=tmp_path, run_id="r", conn=conn, crawler_version=CRAWLER_V,
            extract_log=paths.extract_log_path(tmp_path, "r"), workers=4,
        )
        assert ex.drain() == 0
