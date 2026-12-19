"""docs/units.md is the index of the live system — keep it honest.

Fails if an expected unit disappears from the index, a row loses a
required cell, a systemd unit in systemd/ is not indexed, or a layer
section vanishes from docs/layers.md. Docs that map the running system
need a test, or they rot.
"""

from pathlib import Path

import retired_units

REPO = Path(__file__).resolve().parent.parent
UNITS_DOC = REPO / "docs" / "units.md"
LAYERS_DOC = REPO / "docs" / "layers.md"
SYSTEMD = REPO / "systemd"

# Every operational unit that must appear in the index.
EXPECTED_UNITS = {
    "project-guard",
    "deploy.sh (per service)",
    "pipeline-check",
    "pi-doctor",
    "loop-heartbeat",
    "ntfy-notify",
    "ntfy server",
    "pi-backup",
    "pi-backup-drill",
    "release-watch",
    "service-probe",
    "chaos-drill",
    "ram-mode",
    "mission-control",
    "feed-fresh",
    "feed-watch",
}

REQUIRED_COLUMNS = {"Unit", "Kind", "Schedule", "Config", "State", "Topic", "Verify"}

# Every ## section docs/layers.md must carry.
EXPECTED_LAYERS = {
    "Deploy",
    "Action pins",
    "project-guard",
    "pipeline-check",
    "pi-doctor",
    "loop-heartbeat",
    "feed-fresh",
    "Notifications",
    "Backup",
    "Release watching",
    "Service probing",
    "Chaos drills",
}


def _table_rows(text):
    rows = []
    for line in text.splitlines():
        if not line.startswith("|"):
            continue
        cells = [cell.strip() for cell in line.strip().strip("|").split("|")]
        if all(set(cell) <= set("-: ") for cell in cells):  # separator row
            continue
        rows.append(cells)
    return rows


def test_index_lists_every_expected_unit_with_full_rows():
    rows = _table_rows(UNITS_DOC.read_text())
    assert rows, "units.md index table is empty"
    headers = rows[0]
    for col in REQUIRED_COLUMNS:
        assert col in headers, f"index missing column {col!r}"
    indexed = {row[0] for row in rows[1:]}
    missing = EXPECTED_UNITS - indexed
    assert not missing, f"units not indexed in units.md: {sorted(missing)}"
    for row in rows[1:]:
        for col in REQUIRED_COLUMNS:
            assert row[headers.index(col)], f"row {row[0]!r} has empty {col!r} cell"


def test_index_covers_every_systemd_unit():
    indexed = {row[0] for row in _table_rows(UNITS_DOC.read_text())[1:]}
    for unit in SYSTEMD.glob("*.service"):
        stem = unit.name[: -len(".service")]
        assert any(stem in name for name in indexed), (
            f"{unit.name} not covered by units.md index"
        )
        assert (unit.with_suffix(".timer")).exists(), f"{stem} missing its timer"


def test_layers_doc_has_every_layer_section():
    text = LAYERS_DOC.read_text()
    for layer in EXPECTED_LAYERS:
        assert f"## {layer}" in text, f"layers.md missing section '## {layer}'"


PROBE_EXAMPLE = REPO / "templates" / "service-probe.conf.example"

# Owner-retired 2026-09-15 (units + deploy timers disabled, code kept),
# names kept in ./retired-units — the one list pi-doctor, service-probe
# and this file read through `retired_units.py`, so a retirement is one
# edit and probe rows keep matching on every spelling the list carries
# (`cs2-dash`, funnel-side `cs2trk`).
RETIRED = retired_units.load()
RETIRED_UNITS = set(RETIRED.units)
RETIRED_PROBE_TOKENS = set(RETIRED.tokens)


def test_retired_units_are_not_indexed_as_live_units():
    indexed = {row[0] for row in _table_rows(UNITS_DOC.read_text())[1:]}
    stale = RETIRED_UNITS & indexed
    assert not stale, f"retired units still indexed as live: {sorted(stale)}"


def test_probe_example_targets_no_retired_endpoint():
    """The shipped probe example must not resurrect a retired endpoint.

    The live /etc/service-probe.conf is host-local and uncommitted, so the
    example is the only copy a runner can check; a retired name reappearing
    in it would seed a probe row that reads DOWN forever.
    """
    probed = {}
    for line in PROBE_EXAMPLE.read_text().splitlines():
        if line.startswith(("PROBE_HTTP=", "PROBE_DNS=")):
            for item in line.split("=", 1)[1].split(","):
                probed[item.split("=", 1)[0].strip()] = item
    assert len(probed) >= 5, f"probe example parsed only {sorted(probed)}"
    for unit in RETIRED_PROBE_TOKENS:
        hits = [v for k, v in probed.items() if unit in k or unit in v]
        assert not hits, f"probe example still targets retired {unit!r}: {hits}"
