"""Tests for ``sift discover`` — the read-only pre-crawl preview.

The command mirrors ``seed``'s admission filter (host allow-list, dedup,
excludes) but writes nothing. These tests lock that parity and the two hard
invariants the hosted review flow depends on: it touches no disk state, and
it emits the documented JSON shape on stdout. Hermetic — ``--from-json`` +
``respect_robots = false`` means no network.
"""

import json

from click.testing import CliRunner

from sift.cli import main


def _config(tmp_path):
    cfg = tmp_path / "sift.toml"
    cfg.write_text(
        '[site]\n'
        'profile = "sift.sites.generic:GenericProfile"\n'
        "[crawl]\n"
        "respect_robots = false\n"
        "[seed]\n"
        'host_allow = ["example.com"]\n'
        "use_default_excludes = false\n"
    )
    return cfg


def _fixture(tmp_path):
    f = tmp_path / "links.json"
    f.write_text(
        json.dumps(
            {
                "links": [
                    {"url": "https://example.com/a"},
                    {"url": "https://example.com/b"},
                    {"url": "https://other.com/c"},          # out of host_allow
                    {"url": "https://example.com/a"},         # duplicate
                    {"url": "https://example.com/private/x"},  # excluded below
                ]
            }
        )
    )
    return f


def _run(tmp_path, *extra):
    r = CliRunner().invoke(
        main,
        ["discover", "--config", str(_config(tmp_path)), "--from-json", str(_fixture(tmp_path)), *extra],
    )
    assert r.exit_code == 0, r.output
    # Last stdout line is the JSON doc (any source warnings precede it).
    return json.loads(r.output.strip().splitlines()[-1])


def test_discover_filters_and_writes_nothing(tmp_path):
    doc = _run(tmp_path, "--exclude", "/private")

    assert doc["type"] == "discovery"
    assert doc["total"] == 2                        # /a, /b — duplicate collapsed
    assert doc["truncated"] is False
    assert doc["skipped"]["host"] == 1              # other.com
    assert doc["skipped"]["excluded"] == 1          # /private/x
    assert doc["skipped"]["malformed"] == 0
    assert doc["skipped"]["robots"] == 0

    assert len(doc["urls"]) == 2
    for u in doc["urls"]:
        assert set(u) == {"url", "tier", "lastmod"}
        assert "example.com" in u["url"]
        assert "/private" not in u["url"]

    # Hard invariant: read-only. No engine state anywhere under the root.
    assert list(tmp_path.glob("**/manifest.db")) == []
    assert list(tmp_path.glob("**/current")) == []


def test_discover_limit_truncates_but_total_stays_accurate(tmp_path):
    doc = _run(tmp_path, "--exclude", "/private", "--limit", "1")

    assert doc["total"] == 2          # count is accurate past the cap
    assert doc["truncated"] is True
    assert len(doc["urls"]) == 1      # list is what's truncated


def test_discover_requires_a_source(tmp_path):
    r = CliRunner().invoke(main, ["discover", "--config", str(_config(tmp_path))])
    assert r.exit_code != 0
    assert "from-json" in r.output or "from-sitemap" in r.output
