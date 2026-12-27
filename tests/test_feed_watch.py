"""feed-watch — the paging half of feed-fresh, proven by execution.

Every test drives the real CLIs in a subprocess: feed-watch the way its
unit will run it (``sys.executable`` — the 2026-11-19 cron lesson: the
exec bit is an install artefact), the real feed-fresh against fixture
feeds at a pinned instant, and a loopback HTTP sink standing in for the
ntfy root endpoint. Nothing here touches the network beyond loopback,
and nothing writes outside tmp_path.

The board's 2026-12-18 row, clause by clause:

* "a fixture feed forty hours stale pages exactly once with the age in
  the message" — test_forty_hour_stale_fixture_pages_once_with_the_age
  (+ test_more_stale_runs_stay_silent for "exactly");
* "a fresh fixture pages nothing" — test_fresh_fixture_pages_nothing;
* "a stale-to-fresh transition pages the clear once" —
  test_stale_to_fresh_transition_pages_the_clear_once;
* "without the fixture flag the hourly timer's behaviour is
  byte-identical" — test_production_mode_forwards_nothing_and_passes_
  through_byte_identically plus
  test_fixture_flags_are_forwarded_verbatim (the fixture flags are
  --file/--now/--url/--max-hours; without them the probe runs with the
  timer's own arguments and its output passes through unchanged).
"""

import email.utils
import json
import os
import subprocess
import sys
import threading
from datetime import datetime, timedelta, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

HERE = Path(__file__).resolve().parent
REPO = HERE.parent
TOOL = REPO / "feed-watch"
PROBE = REPO / "feed-fresh"

# The pinned instant every fixture is built against — no wall clock, no
# live site, and the feed-fresh subprocess gets the same instant via
# --now so the age it prints is deterministic.
NOW = datetime(2026, 12, 19, 12, 0, 0, tzinfo=timezone.utc)
NOW_ISO = NOW.isoformat()

STALE_LINE = ("feed-fresh: STALE — newest post 2026-12-17T20:00:00+00:00, "
              "40.0 h old, limit 36 h: the devlog has not posted for 40.0 h")
OK_LINE = ("feed-fresh: OK — newest post 2026-12-19T06:00:00+00:00, "
           "6.0 h old (limit 36 h)")


# --------------------------------------------------------------- fixtures

def rfc822(dt):
    return email.utils.format_datetime(dt)


def rss(items, build=None):
    """Build this site's RSS shape. `items` are (pubDate, title) pairs."""
    build = build or (NOW - timedelta(hours=1))
    body = "\n".join(
        f"    <item>\n      <title>{title}</title>\n"
        f"      <link>https://pkia.github.io/blog/x.html</link>\n"
        f"      <pubDate>{pub}</pubDate>\n"
        "    </item>"
        for pub, title in items
    )
    return (
        '<?xml version="1.0" encoding="UTF-8"?>\n'
        '<rss version="2.0" xmlns:atom="http://www.w3.org/2005/Atom">\n'
        "  <channel>\n"
        "    <title>EV — Devlog</title>\n"
        f"    <lastBuildDate>{rfc822(build)}</lastBuildDate>\n"
        f"{body}\n"
        "  </channel>\n</rss>\n"
    )


class Sink:
    """One loopback HTTP server standing in for the ntfy root endpoint."""

    def __init__(self):
        self.posts = []
        outer = self

        class Handler(BaseHTTPRequestHandler):
            def do_POST(self):                       # noqa: N802
                length = int(self.headers.get("Content-Length") or 0)
                body = self.rfile.read(length).decode("utf-8", "replace")
                try:
                    outer.posts.append(json.loads(body))
                except ValueError:
                    outer.posts.append({"raw": body})
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                self.wfile.write(b"{}")
                outer.headers.append(dict(self.headers))

            def log_message(self, *args):            # keep pytest output clean
                pass

        self.headers = []
        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.thread = threading.Thread(target=self.server.serve_forever,
                                       daemon=True)

    def __enter__(self):
        self.thread.start()
        return self

    def __exit__(self, *exc):
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=5)
        return False

    @property
    def url(self):
        host, port = self.server.server_address[:2]
        return f"http://{host}:{port}"


def write_env(tmp_path, sink_url, *, feed_fresh=None, extra="", path=None):
    """Config file + env for one feed-watch run, both inside tmp_path."""
    conf = tmp_path / "feed-watch.conf"
    lines = [f"NTFY_URL={sink_url}", "NTFY_TOKEN=drill-token",
             "NTFY_TOPIC=drill", "TIMEOUT_SECS=5"]
    if feed_fresh:
        lines.append(f"FEED_FRESH={feed_fresh}")
    if extra:
        lines.append(extra)
    conf.write_text("\n".join(lines) + "\n", encoding="utf-8")
    env = dict(os.environ)
    # The box's real mute file must never silence a test run.
    env["NTFY_MUTE_FILE"] = str(tmp_path / "no-such-mute")
    if path:
        env["PATH"] = path
    return conf, env


def run_tool(tmp_path, sink_url, *, feed=None, now=NOW_ISO, state=None,
             feed_fresh=str(PROBE), extra="", dry_run=False, more=(),
             path=None):
    conf, env = write_env(tmp_path, sink_url, feed_fresh=feed_fresh,
                          extra=extra, path=path)
    state = state or (tmp_path / "state.json")
    argv = [sys.executable, str(TOOL), "--config", str(conf),
            "--state", str(state)]
    if feed is not None:
        argv += ["--file", str(feed)]
    if now is not None:
        argv += ["--now", now]
    if dry_run:
        argv.append("--dry-run")
    argv += list(more)
    proc = subprocess.run(argv, env=env, cwd=str(REPO),
                          stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                          text=True, timeout=120, check=False)
    return proc, state


def read_state(path):
    return json.loads(Path(path).read_text(encoding="utf-8"))


def ledger_text(state_path):
    return (Path(state_path).parent / "pages.log").read_text("utf-8")


def make_stub(tmp_path, *, line, rc, to_stderr=False):
    """A stub feed-fresh on PATH: records its argv, prints one line, exits."""
    bindir = tmp_path / "bin"
    bindir.mkdir(exist_ok=True)
    record = tmp_path / "argv.txt"
    stream = ">&2" if to_stderr else ""
    stub = bindir / "feed-fresh"
    stub.write_text(
        "#!/bin/sh\n"
        ": > \"$STUB_RECORD\"\n"
        "for a in \"$@\"; do printf '%s\\n' \"$a\" >> \"$STUB_RECORD\"; done\n"
        f"echo \"$STUB_LINE\" {stream}\n"
        f"exit {rc}\n",
        encoding="utf-8")
    stub.chmod(0o755)
    env_note = {"STUB_RECORD": str(record), "STUB_LINE": line}
    return stub, record, env_note, str(bindir)


def run_stub_tool(tmp_path, sink_url, *, feed=None, now=None, more=(),
                  stub_env=None, feed_fresh="feed-fresh"):
    conf, env = write_env(tmp_path, sink_url, feed_fresh=feed_fresh)
    env.update(stub_env or {})
    env["PATH"] = str(tmp_path / "bin") + os.pathsep + env.get("PATH", "")
    state = tmp_path / "state.json"
    argv = [sys.executable, str(TOOL), "--config", str(conf),
            "--state", str(state)]
    if feed is not None:
        argv += ["--file", str(feed)]
    if now is not None:
        argv += ["--now", now]
    argv += list(more)
    proc = subprocess.run(argv, env=env, cwd=str(REPO),
                          stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                          text=True, timeout=120, check=False)
    return proc, state


# ---------------------------------------------------------------- paging

def test_forty_hour_stale_fixture_pages_once_with_the_age(tmp_path):
    feed = tmp_path / "stale.xml"
    feed.write_text(rss([(rfc822(NOW - timedelta(hours=40)), "Cycle 90")]),
                    encoding="utf-8")
    with Sink() as sink:
        proc, state = run_tool(tmp_path, sink.url, feed=feed)
        assert proc.returncode == 1, proc.stdout + proc.stderr
        assert len(sink.posts) == 1
        post = sink.posts[0]
        assert post["topic"] == "drill"
        assert "DEVLOG FEED STALE" in post["title"]
        # The page names the measured age, not just "it is stale".
        assert "40.0 h" in post["title"]
        assert "40.0 h" in post["message"]
        # The page is authenticated, like every other publisher here.
        assert sink.headers[0]["Authorization"] == "Bearer drill-token"
        record = read_state(state)
        assert record["status"] == "stale"
        assert record["exit_code"] == 1
        assert record["pages"] == 1
        assert record["since"]
        # The page ledger: one line, under feed-watch's own verdict word,
        # carrying the exit code and the measured age.
        line = ledger_text(state)
        assert line.count("\n") == 1
        assert "  stale" in line
        assert "rc=1" in line
        assert "age=40.0" in line


def test_more_stale_runs_stay_silent(tmp_path):
    feed = tmp_path / "stale.xml"
    feed.write_text(rss([(rfc822(NOW - timedelta(hours=40)), "Cycle 90")]),
                    encoding="utf-8")
    with Sink() as sink:
        proc, state = run_tool(tmp_path, sink.url, feed=feed)
        assert proc.returncode == 1
        assert len(sink.posts) == 1
        first_ledger = ledger_text(state)
        first_since = read_state(state)["since"]
        for _ in range(3):
            proc, state = run_tool(tmp_path, sink.url, feed=feed,
                                   state=state)
            assert proc.returncode == 1
        assert len(sink.posts) == 1                 # exactly once, still
        assert ledger_text(state) == first_ledger   # nothing new written
        assert read_state(state)["pages"] == 1
        assert read_state(state)["since"] == first_since


def test_fresh_fixture_pages_nothing(tmp_path):
    feed = tmp_path / "fresh.xml"
    feed.write_text(rss([(rfc822(NOW - timedelta(hours=6)), "Cycle 91")]),
                    encoding="utf-8")
    with Sink() as sink:
        proc, state = run_tool(tmp_path, sink.url, feed=feed)
        assert proc.returncode == 0, proc.stdout + proc.stderr
        assert "OK" in proc.stdout                   # the probe's own line
        assert sink.posts == []                      # a fresh first run pages
        assert not (Path(state).parent / "pages.log").exists()
        record = read_state(state)
        assert record["status"] == "fresh"
        assert record["pages"] == 0


def test_stale_to_fresh_transition_pages_the_clear_once(tmp_path):
    stale_feed = tmp_path / "stale.xml"
    stale_feed.write_text(
        rss([(rfc822(NOW - timedelta(hours=40)), "Cycle 90")]),
        encoding="utf-8")
    fresh_feed = tmp_path / "fresh.xml"
    fresh_feed.write_text(
        rss([(rfc822(NOW - timedelta(hours=2)), "Cycle 91")]),
        encoding="utf-8")
    with Sink() as sink:
        proc, state = run_tool(tmp_path, sink.url, feed=stale_feed)
        assert proc.returncode == 1
        assert len(sink.posts) == 1
        since = read_state(state)["since"]
        proc, state = run_tool(tmp_path, sink.url, feed=fresh_feed,
                               state=state)
        assert proc.returncode == 0
        assert len(sink.posts) == 2                  # the clear, once
        clear = sink.posts[1]
        assert "BACK TO FRESH" in clear["title"]
        assert "Back to fresh after" in clear["message"]
        assert since in clear["message"]
        proc, state = run_tool(tmp_path, sink.url, feed=fresh_feed,
                               state=state)
        assert proc.returncode == 0
        assert len(sink.posts) == 2                  # and then silent
        assert read_state(state)["pages"] == 2


# ------------------------------------------- the byte-identical clause

def test_production_mode_forwards_nothing_and_passes_through_byte_identically(tmp_path):
    """Without the fixture flags the probe runs exactly as the timer runs
    it — zero extra arguments — and its output passes through verbatim,
    which is what keeps the hourly behaviour byte-identical."""
    with Sink() as sink:
        stub, record, stub_env, _ = make_stub(tmp_path, line=OK_LINE, rc=0)
        proc, state = run_stub_tool(tmp_path, sink.url, stub_env=stub_env)
        assert proc.returncode == 0, proc.stdout + proc.stderr
        # stdout is the probe's own line, byte for byte, and nothing else.
        assert proc.stdout == OK_LINE + "\n"
        # The probe was invoked with no arguments at all.
        assert record.read_text("utf-8") == ""
        record_state = read_state(state)
        assert record_state["status"] == "fresh"
        assert record_state["pages"] == 0


def test_fixture_flags_are_forwarded_verbatim(tmp_path):
    """The fixture flags reach feed-fresh exactly as written — --max-hours
    36 stays 36, not 36.0 — so a drill and the timer share one spelling."""
    with Sink() as sink:
        stub, record, stub_env, _ = make_stub(tmp_path, line=OK_LINE, rc=0)
        feed = tmp_path / "fixture.xml"
        feed.write_text("irrelevant — the stub never reads it",
                        encoding="utf-8")
        proc, state = run_stub_tool(
            tmp_path, sink.url, feed=feed, now=NOW_ISO,
            more=("--max-hours", "36"), stub_env=stub_env)
        assert proc.returncode == 0
        argv = record.read_text("utf-8").splitlines()
        assert argv == ["--file", str(feed), "--now", NOW_ISO,
                        "--max-hours", "36"]
        # --url forwards the same verbatim way.
        proc, state = run_stub_tool(
            tmp_path, sink.url, more=("--url", "https://example.test/feed"),
            stub_env=stub_env)
        assert record.read_text("utf-8").splitlines() == \
            ["--url", "https://example.test/feed"]


def test_probe_fault_line_passes_through_with_its_rc(tmp_path):
    """feed-fresh puts its fault lines on stderr; through feed-watch they
    land in the run's output with the exit code preserved."""
    with Sink() as sink:
        stub, record, stub_env, _ = make_stub(
            tmp_path, line=STALE_LINE, rc=1, to_stderr=True)
        proc, state = run_stub_tool(tmp_path, sink.url, stub_env=stub_env)
        assert proc.returncode == 1
        assert STALE_LINE in proc.stdout
        assert read_state(state)["status"] == "stale"


# ----------------------------------------------------- the other verdicts

def test_unfetchable_feed_pages_once_as_unmeasurable(tmp_path):
    with Sink() as sink:
        proc, state = run_tool(tmp_path, sink.url,
                               feed=tmp_path / "no-such-feed.xml")
        assert proc.returncode == 2
        assert len(sink.posts) == 1
        post = sink.posts[0]
        assert "UNMEASURABLE" in post["title"]
        assert "could not read feed" in post["message"]
        record = read_state(state)
        assert record["status"] == "unmeasurable"
        assert record["pages"] == 1
        line = ledger_text(state)
        assert "unmeasurable" in line
        assert "age=-" in line                   # no age was measured


def test_missing_probe_is_probe_error_and_exits_4(tmp_path):
    with Sink() as sink:
        proc, state = run_tool(tmp_path, sink.url,
                               feed_fresh=str(tmp_path / "no-such-probe"))
        assert proc.returncode == 4
        assert len(sink.posts) == 1
        assert "PROBE ERROR" in sink.posts[0]["title"]
        assert "could not run" in sink.posts[0]["message"]
        assert read_state(state)["status"] == "probe-error"


# ---------------------------------------------------------------- ledger

def test_ledger_rotates_at_its_cap_instead_of_growing(tmp_path):
    stale_feed = tmp_path / "stale.xml"
    stale_feed.write_text(
        rss([(rfc822(NOW - timedelta(hours=40)), "Cycle 90")]),
        encoding="utf-8")
    fresh_feed = tmp_path / "fresh.xml"
    fresh_feed.write_text(
        rss([(rfc822(NOW - timedelta(hours=2)), "Cycle 91")]),
        encoding="utf-8")
    with Sink() as sink:
        # Three page events at a cap of 2: 1 line live, 2 in .1.
        for feed in (stale_feed, fresh_feed, stale_feed):
            proc, state = run_tool(tmp_path, sink.url, feed=feed,
                                   extra="LEDGER_MAX_LINES=2")
            assert proc.returncode in (0, 1)
        assert len(sink.posts) == 3
        live = Path(state).parent / "pages.log"
        rotated = Path(state).parent / "pages.log.1"
        assert len(live.read_text("utf-8").splitlines()) == 1
        assert len(rotated.read_text("utf-8").splitlines()) == 2


def test_history_prints_the_ledger_and_the_newest_run_and_writes_nothing(tmp_path):
    stale_feed = tmp_path / "stale.xml"
    stale_feed.write_text(
        rss([(rfc822(NOW - timedelta(hours=40)), "Cycle 90")]),
        encoding="utf-8")
    fresh_feed = tmp_path / "fresh.xml"
    fresh_feed.write_text(
        rss([(rfc822(NOW - timedelta(hours=2)), "Cycle 91")]),
        encoding="utf-8")
    with Sink() as sink:
        run_tool(tmp_path, sink.url, feed=stale_feed)
        proc, state = run_tool(tmp_path, sink.url, feed=fresh_feed)
        ledger = Path(state).parent / "pages.log"
        # A hand-seeded out-of-window line and a junk line: the reader
        # must show neither, but count both honestly.
        with open(ledger, "a", encoding="utf-8") as fh:
            fh.write("2026-12-17T00:00:00+00:00  stale        rc=1"
                     "     age=90.0\n")
            fh.write("this line is not ours\n")
        before_state = Path(state).read_bytes()
        before_ledger = ledger.read_bytes()
        before_mtime = ledger.stat().st_mtime_ns
        proc, state = run_tool(tmp_path, sink.url, feed=None, now=None,
                               state=state, more=("--history",))
        assert proc.returncode == 0
        assert "feed-watch page ledger" in proc.stdout
        assert "newest run:" in proc.stdout
        # Both real page lines are shown, oldest first.
        lines = [ln for ln in proc.stdout.splitlines() if "rc=" in ln]
        assert len(lines) == 2
        assert "stale" in lines[0] and "fresh" in lines[1]
        assert "2 page(s) in the last 24 h" in proc.stdout
        assert "4 line(s)" in proc.stdout
        assert "1 unreadable line(s) skipped" in proc.stdout
        # The reader writes nothing.
        assert Path(state).read_bytes() == before_state
        assert ledger.read_bytes() == before_ledger
        assert ledger.stat().st_mtime_ns == before_mtime


def test_dry_run_decides_but_publishes_and_writes_nothing(tmp_path):
    feed = tmp_path / "stale.xml"
    feed.write_text(rss([(rfc822(NOW - timedelta(hours=40)), "Cycle 90")]),
                    encoding="utf-8")
    with Sink() as sink:
        proc, state = run_tool(tmp_path, sink.url, feed=feed, dry_run=True)
        assert proc.returncode == 1                  # the verdict stands
        assert sink.posts == []
        assert "would page" in proc.stdout
        assert not Path(state).exists()
        assert not (Path(state).parent / "pages.log").exists()


# ------------------------------------------------------------- resolution

def test_probe_resolves_to_the_sibling_without_path(tmp_path):
    """The 2026-11-18 lesson: a bare probe name must resolve to the copy
    beside the script when PATH cannot find it — the runner's PATH, not
    the dev box's."""
    feed = tmp_path / "stale.xml"
    feed.write_text(rss([(rfc822(NOW - timedelta(hours=40)), "Cycle 90")]),
                    encoding="utf-8")
    with Sink() as sink:
        proc, state = run_tool(tmp_path, sink.url, feed=feed,
                               feed_fresh="feed-fresh",
                               path="/usr/bin:/bin")
        assert proc.returncode == 1, proc.stdout + proc.stderr
        assert len(sink.posts) == 1
        assert read_state(state)["status"] == "stale"


# ------------------------------------------------------------- --stale
# The 2026-12-25 row: feed-watch has no age verdict of its own, so a dead
# timer looked like a quiet night. These drive the real CLI against state
# fixtures at the wall clock (the store is written by run(), so the shape
# is the one run() writes).

def write_run_state(path, hours_ago=0.4, name="state.json"):
    """A state.json as run() leaves it, stamped hours_ago from now."""
    stamp = datetime.now(timezone.utc) - timedelta(hours=hours_ago)
    record = {"status": "fresh", "exit_code": 0,
              "since": stamp.isoformat(timespec="seconds"),
              "checked_at": stamp.isoformat(timespec="seconds"), "pages": 0}
    (path / name).write_text(json.dumps(record), encoding="utf-8")
    return record


def reader(tmp_path, *flags, state=None, conf=None):
    """Run feed-watch's reader flags: no probe, no ntfy, no config needed."""
    cfg = conf or (tmp_path / "no-such.conf")
    env = dict(os.environ)
    env["NTFY_MUTE_FILE"] = str(tmp_path / "no-such-mute")
    argv = [sys.executable, str(TOOL), "--config", str(cfg)]
    if state is not None:
        argv += ["--state", str(state)]
    argv += list(flags)
    return subprocess.run(argv, env=env, cwd=str(REPO),
                          stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                          text=True, timeout=60, check=False)


def test_a_three_hour_old_state_is_stale(tmp_path):
    """The row's headline: three hours with no run is a fault, not silence."""
    write_run_state(tmp_path, hours_ago=3.5)
    state = tmp_path / "state.json"
    before = state.read_bytes()
    proc = reader(tmp_path, "--stale", state=state)
    assert proc.returncode == 1, proc.stdout + proc.stderr
    assert "feed-watch: STALE — newest run 3.5 h ago" in proc.stderr
    assert "limit 2 h" in proc.stderr
    assert str(state) in proc.stderr
    assert proc.stdout == ""
    assert state.read_bytes() == before


def test_a_fresh_state_passes(tmp_path):
    write_run_state(tmp_path, hours_ago=0.4)
    state = tmp_path / "state.json"
    proc = reader(tmp_path, "--stale", state=state)
    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert proc.stdout.strip() == (
        "feed-watch: OK — newest run 0.4 h ago, limit 2 h"), proc.stdout
    assert proc.stderr == ""


def test_a_missing_state_is_unmeasurable_not_fresh(tmp_path):
    state = tmp_path / "never-written.json"
    proc = reader(tmp_path, "--stale", state=state)
    assert proc.returncode == 2, proc.stdout + proc.stderr
    assert "UNMEASURABLE" in proc.stderr
    assert str(state) in proc.stderr
    assert proc.stdout == ""
    assert not state.exists()


@pytest.mark.parametrize("content, named", [
    ("{not json", "is not JSON"),
    ('["a list"]', "is not an object"),
    ('{"status": "fresh"}', "carries no checked_at"),
    ('{"checked_at": "yesterday"}', "unparseable checked_at"),
])
def test_a_state_the_tool_cannot_date_is_unmeasurable(tmp_path, content,
                                                      named):
    state = tmp_path / "state.json"
    state.write_text(content, encoding="utf-8")
    proc = reader(tmp_path, "--stale", state=state)
    assert proc.returncode == 2, proc.stdout + proc.stderr
    assert "UNMEASURABLE" in proc.stderr and named in proc.stderr
    assert str(state) in proc.stderr


def test_stale_after_moves_the_limit_and_config_sets_the_default(tmp_path):
    write_run_state(tmp_path, hours_ago=3.5)
    state = tmp_path / "state.json"
    lenient = reader(tmp_path, "--stale-after", "4", state=state)
    assert lenient.returncode == 0, lenient.stdout + lenient.stderr
    assert "limit 4 h" in lenient.stdout
    strict = reader(tmp_path, "--stale-after", "1", state=state)
    assert strict.returncode == 1, strict.stdout + strict.stderr
    assert "limit 1 h" in strict.stderr
    conf = tmp_path / "feed-watch.conf"
    conf.write_text("STALE_AFTER_HOURS=5\n", encoding="utf-8")
    configured = reader(tmp_path, "--stale", state=state, conf=conf)
    assert configured.returncode == 0, configured.stdout + configured.stderr
    assert "limit 5 h" in configured.stdout


def test_a_bad_stale_after_is_refused(tmp_path):
    write_run_state(tmp_path, hours_ago=0.1)
    state = tmp_path / "state.json"
    proc = reader(tmp_path, "--stale-after", "0", state=state)
    assert proc.returncode == 2
    assert "must be greater than zero" in proc.stderr


def test_a_future_stamp_is_not_stale(tmp_path):
    write_run_state(tmp_path, hours_ago=-1.0)
    state = tmp_path / "state.json"
    proc = reader(tmp_path, "--stale", state=state)
    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert "-1.0 h ago" in proc.stdout


def test_the_readers_run_no_probe_and_write_nothing(tmp_path):
    """Both readers are cheap and inert: a broken FEED_FRESH cannot matter."""
    write_run_state(tmp_path, hours_ago=3.5)
    state = tmp_path / "state.json"
    ledger = tmp_path / "pages.log"
    old = datetime.now(timezone.utc) - timedelta(hours=30)
    ledger.write_text(
        f"{old.isoformat(timespec='seconds')}"
        "  stale          rc=1    age=40.0\n", encoding="utf-8")
    conf = tmp_path / "feed-watch.conf"
    conf.write_text("FEED_FRESH=/no/such/probe\n", encoding="utf-8")

    def snapshot():
        return {p.name: (p.read_bytes(), p.stat().st_mtime_ns)
                for p in (state, ledger)}

    before = snapshot()
    stale = reader(tmp_path, "--stale", state=state, conf=conf)
    history = reader(tmp_path, "--history", state=state, conf=conf)
    both = reader(tmp_path, "--history", "--stale", state=state, conf=conf)
    assert stale.returncode == 1
    assert history.returncode == 0
    assert both.returncode == 1
    assert "newest run:" in both.stdout
    assert "0 page(s) in the last 24 h" in both.stdout
    assert snapshot() == before
    assert not (tmp_path / "state.json.tmp").exists()
    assert "could not run" not in (stale.stderr + history.stdout
                                   + both.stderr)
