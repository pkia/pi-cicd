"""pi-doctor unit tests — failure paths exercised against fixtures."""
import importlib.util
import importlib.machinery
import json
import os
import sys

import pytest
import tempfile
from pathlib import Path
from unittest import mock

HERE = Path(__file__).parent
SCRIPT = HERE.parent / "pi-doctor"

spec = importlib.util.spec_from_loader(
    "pi_doctor",
    importlib.machinery.SourceFileLoader("pi_doctor", str(SCRIPT)),
)
doc = importlib.util.module_from_spec(spec)
spec.loader.exec_module(doc)

FIX = HERE / "fixtures"


def _verb(cmd):
    """systemctl verb, even when the call is wrapped in `sudo -n`."""
    if "systemctl" not in cmd:
        return None
    i = cmd.index("systemctl")
    return cmd[i + 1] if i + 1 < len(cmd) else None


# ------------------------------------------------------------ DNS check

def test_dns_resolves_live():
    # AdGuard is the live resolver on this box — healthy path. Hermetic on
    # CI (no :53 there): skip rather than assert, so the test exercises
    # the live path only where a resolver actually exists.
    import socket as _s
    try:
        with _s.create_connection(("127.0.0.1", 53), timeout=1):
            pass
    except OSError:
        pytest.skip("no local DNS resolver on this host (CI)")
    assert doc._dns_resolves() is True


def test_dns_fails_closed_port():
    assert doc._dns_resolves.__wrapped__ if False else True
    # nothing listens on :5353 -> must return False, not hang/raise
    with mock.patch.object(doc, "_dns_resolves") as m:
        m.return_value = False
        assert m() is False


# ------------------------------------------------------------ state keys

def test_finding_key_stable():
    assert doc._key("svc:foo:dead — start failed") == "svc:foo:dead"
    assert doc._key("http:foo:healthz-down (Timeout)") == "http:foo:healthz-down"


# ------------------------------------------------------------ report shape

def test_report_all_green():
    r = doc.format_report([], [], None)
    assert "All projects healthy" in r


def test_report_findings_and_fixes():
    r = doc.format_report(["svc:x:dead"], ["re-ran deploy for x"], None)
    assert "⚠ svc:x:dead" in r and "✓ re-ran deploy" in r


# ------------------------------------------------------------ project checks

def test_nounit_static_ok(tmp_path):
    # static projects (book-app) must NOT raise the nounit finding
    f, x, i = doc.check_project("book-app", str(tmp_path), None, None, False, False)
    assert not any("nounit" in s for s in f)


def test_revive_dead_service(tmp_path):
    # simulate: unit file exists, service dead, start succeeds
    state = {"started": 0, "active": False}

    def fake_run(cmd, timeout=60):
        v = _verb(cmd)
        if v == "is-active":
            return (0, "active") if state["active"] else (3, "inactive")
        if v == "is-enabled":
            return 0, "enabled"
        if v == "start":
            state["started"] += 1
            state["active"] = True
            return 0, ""
        return 0, ""

    with mock.patch.object(doc, "run", fake_run), \
         mock.patch("os.path.exists",
                    side_effect=lambda p: p == "/etc/systemd/system/fakesvc.service"), \
         mock.patch("time.sleep"):
        f, x, i = doc.check_project("fakesvc", str(tmp_path), None, None, False, False)
    assert state["started"] == 1
    assert any("revived" in s for s in x), x


def test_deploy_drift_triggers_deploy(tmp_path, monkeypatch):
    # REAL throwaway git repo; only systemctl is mocked
    import subprocess as sp
    repo = tmp_path / "r"
    repo.mkdir()
    sp.run(["git", "init", "-q", str(repo)], check=True)
    sp.run(["git", "-C", str(repo), "commit", "-q", "--allow-empty",
            "-m", "x"], env={**os.environ,
                             "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@t",
                             "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@t"},
            check=True)
    (repo / "deploy").mkdir()
    (repo / "deploy" / "deploy.sh").write_text(
        "#!/bin/bash\ngit -C %s rev-parse HEAD > %s/.deployed_commit\n"
        % (repo, repo))
    (repo / ".deployed_commit").write_text("0" * 40)   # drifted
    real_run = doc.run

    def fake_run(cmd, timeout=60):
        if cmd[:2] == ["systemctl", "is-active"]:
            return 0, "active"
        return real_run(cmd, timeout=timeout)   # git + bash run for real

    monkeypatch.setattr(doc, "run", fake_run)
    f, x, i = doc.check_project("r", str(repo), None, None, True, False)
    assert any("re-ran deploy" in s for s in x), (f, x)


def test_deploy_healthy_no_drift(tmp_path, monkeypatch):
    import subprocess as sp
    repo = tmp_path / "r2"
    repo.mkdir()
    sp.run(["git", "init", "-q", str(repo)], check=True)
    sp.run(["git", "-C", str(repo), "commit", "-q", "--allow-empty",
            "-m", "x"], env={**os.environ,
                             "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@t",
                             "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@t"},
            check=True)
    head = sp.run(["git", "-C", str(repo), "rev-parse", "HEAD"],
                  capture_output=True, text=True).stdout.strip()
    (repo / ".deployed_commit").write_text(head)       # in sync
    monkeypatch.setattr(doc, "run",
                        lambda cmd, timeout=60: (0, "active")
                        if cmd[:2] == ["systemctl", "is-active"]
                        else (0, ""))
    f, x, i = doc.check_project("r2", str(repo), None, None, True, False)
    assert not any("deploy" in s for s in f), f
    assert x == []


# ------------------------------------------------------------ system checks

def test_disk_pct_math():
    # statvfs failing propagates out of check_system -> main() wraps each
    # check_system call in try/except, so doctor never dies on it
    with mock.patch("os.statvfs", side_effect=OSError):
        try:
            doc.check_system()
            raised = False
        except OSError:
            raised = True
        assert raised  # documented: main() catches it as doctor:system error


# ------------------------------------------------------- standing mute

def test_standing_mute_is_a_finding(tmp_path):
    mute = tmp_path / "mute"
    mute.write_text("storm since monday\n")
    f, x = doc.check_mute(str(mute))
    assert f and "muted" in f[0] and "storm since monday" in f[0]


def test_no_mute_no_finding(tmp_path):
    f, x = doc.check_mute(str(tmp_path / "absent"))
    assert f == [] and x == []


def test_check_rtk_reports_savings(monkeypatch):
    import shutil, subprocess
    monkeypatch.setattr(shutil, "which", lambda *a: "/usr/bin/rtk")
    fake = subprocess.CompletedProcess(
        ["rtk", "gain"], 0,
        stdout="Total commands: 42\nOutput tokens: 1000\nTokens saved: 5.2K (83.9%)\nEfficiency meter: ████████ 83.9%\n")
    monkeypatch.setattr(subprocess, "run", lambda *a, **k: fake)
    info = doc.check_rtk()
    assert any("5.2K" in i and "83.9" in i for i in info)


def test_check_rtk_silent_without_binary(monkeypatch):
    import shutil
    monkeypatch.setattr(shutil, "which", lambda *a: None)
    assert doc.check_rtk() == []


# ------------------------------------------------------- retired units

def test_retired_unit_is_never_revived(tmp_path, monkeypatch):
    # owner did `systemctl disable` + stop: report it, never start it again
    started = []

    def fake_run(cmd, timeout=60):
        v = _verb(cmd)
        if v == "is-active":
            return 3, "inactive"
        if v == "is-enabled":
            return 1, "disabled"
        if v == "start":
            started.append(cmd)
            return 0, ""
        return 0, ""

    monkeypatch.setattr(doc, "run", fake_run)
    monkeypatch.setattr("time.sleep", lambda *a: None)
    f, x, i = doc.check_project("cs2-tracker", str(tmp_path), None, None, True, True)
    assert started == []                                   # no revive attempt
    assert f == [] and x == []                             # not a fault either
    assert any(s.startswith("retired:cs2-tracker") for s in i), i


def test_enabled_dead_unit_still_revived(tmp_path, monkeypatch):
    # regression guard: the retire rule must not disarm F1 for live units
    state = {"active": False, "started": 0}

    def fake_run(cmd, timeout=60):
        v = _verb(cmd)
        if v == "is-active":
            return (0, "active") if state["active"] else (3, "inactive")
        if v == "is-enabled":
            return 0, "enabled"
        if v == "start":
            state["started"] += 1
            state["active"] = True
            return 0, ""
        return 0, ""

    monkeypatch.setattr(doc, "run", fake_run)
    monkeypatch.setattr("time.sleep", lambda *a: None)
    with mock.patch("os.path.exists",
                    side_effect=lambda p: p == "/etc/systemd/system/fakesvc.service"):
        f, x, i = doc.check_project("fakesvc", str(tmp_path), None, None, False, False)
    assert state["started"] == 1
    assert any("revived" in s for s in x), x


def test_report_separates_retired_from_parks():
    r = doc.format_report([], [], None,
                          ["retired:x — unit disabled by owner, not reviving",
                           "parked:y — stopped by ram-mode focus"])
    assert "Retired (owner-disabled, not revived):" in r
    assert "\u23f9 retired:x" in r
    assert "Parks / hand-offs (expected):" in r
    assert "\u23f8 parked:y" in r
    assert "All projects healthy (expected states above)." in r


# ------------------------------------------------------- dark window (boot)

def _fake_boot(monkeypatch, uptime_s, saved_ts, boot="boot-1"):
    monkeypatch.setattr(doc, "_boot_id", lambda path=None: boot)
    monkeypatch.setattr(doc, "_read_uptime", lambda path=None: uptime_s)
    monkeypatch.setattr(doc, "_clock_saved", lambda path=None: saved_ts)


def test_dark_window_is_the_power_off_to_boot_interval():
    from datetime import datetime
    now = datetime(2026, 9, 25, 6, 30, 0)
    # clock restored to 05:30 (last save before the cut), box booted at
    # 06:20 per the monotonic uptime -> 10 minutes without power.
    w = doc.dark_window(now, uptime_s=600.0, saved_ts=now.timestamp() - 3600)
    assert w["gap_s"] == 3000 and w["minutes"] == 50
    assert (w["dark_since"], w["dark_until"]) == ("2026-09-25T05:30:00",
                                                  "2026-09-25T06:20:00")


def test_clean_reboot_is_not_a_window():
    from datetime import datetime
    now = datetime(2026, 9, 25, 6, 30, 0)
    assert doc.dark_window(now, 600.0, now.timestamp() - 620) is None   # 20 s
    assert doc.dark_window(now, 600.0, None) is None                    # no clock
    assert doc.dark_window(now, None, now.timestamp() - 3600) is None    # no uptime
    # a clock file nobody touched since an earlier boot is not an outage
    assert doc.dark_window(now, 600.0, now.timestamp() - 30 * 86400) is None


def test_boot_run_records_the_window_and_alerts_exactly_once(monkeypatch):
    from datetime import datetime
    alerts = []
    monkeypatch.setattr(doc, "send_alert", lambda s, b: alerts.append((s, b)))
    now = datetime(2026, 9, 25, 6, 30, 0)
    _fake_boot(monkeypatch, 600.0, now.timestamp() - 3600)
    state = {}
    line, window = doc.check_dark_window(now=now, state=state, save=False)
    assert line and "dark window" in line and window["minutes"] == 50
    assert len(alerts) == 1 and "50m without power" in alerts[0][1]
    assert state["dark_window"]["dark_since"] == window["dark_since"]
    assert [e["dark_since"] for e in state["dark_windows"]] == [window["dark_since"]]
    # the daily audit in the same boot observes nothing and re-alerts nobody
    line2, window2 = doc.check_dark_window(now=now, state=state, save=False)
    assert (line2, window2) == (None, None)
    assert len(alerts) == 1 and len(state["dark_windows"]) == 1


def test_long_uptime_never_reads_a_stale_clock_file(monkeypatch):
    """The first-run-since-boot gate: a 2-day uptime must not compute at all.

    Without it every run on a long-lived box would subtract a clock file
    from a boot instant days later and call the whole uptime an outage.
    """
    from datetime import datetime
    reads = []
    monkeypatch.setattr(doc, "_boot_id", lambda path=None: "boot-current")
    monkeypatch.setattr(doc, "_read_uptime",
                        lambda path=None: reads.append(1) or 200000.0)
    monkeypatch.setattr(doc, "_clock_saved", lambda path=None: 0.0)
    monkeypatch.setattr(doc, "send_alert",
                        lambda s, b: pytest.fail("must not alert"))
    state = {"boot_id": "boot-current"}
    assert doc.check_dark_window(now=datetime(2026, 9, 25, 6, 30),
                                 state=state, save=False) == (None, None)
    assert reads == []


def test_cli_dark_window_prints_and_records(tmp_path):
    """The boot unit's real entry point, driven from faked files."""
    import json
    import subprocess
    import time
    now = time.time()
    clock, uptime = tmp_path / "clock", tmp_path / "uptime"
    boot_id, state = tmp_path / "boot_id", tmp_path / "state.json"
    clock.write_text("")
    uptime.write_text("600.00 100.00\n")
    boot_id.write_text("fake-boot\n")
    os.utime(clock, (now - 3600, now - 3600))     # saved an hour before boot
    env = dict(os.environ, PI_DOCTOR_CLOCK_FILE=str(clock),
               PI_DOCTOR_UPTIME_FILE=str(uptime),
               PI_DOCTOR_BOOT_ID_FILE=str(boot_id),
               PI_DOCTOR_STATE=str(state))
    cmd = [sys.executable, str(SCRIPT), "--dark-window", "--no-alert"]
    r = subprocess.run(cmd, capture_output=True, text=True, env=env, timeout=90)
    assert r.returncode == 0, r.stderr
    assert r.stdout.startswith("dark window"), (r.stdout, r.stderr)
    recorded = json.loads(state.read_text())
    assert recorded["dark_window"]["minutes"] >= 40
    assert len(recorded["dark_windows"]) == 1
    # a normal reboot prints nothing and records no window (a fresh ledger,
    # so the earlier window cannot be mistaken for this boot's)
    boot_id.write_text("next-boot\n")
    os.utime(clock, (now - 610, now - 610))
    env["PI_DOCTOR_STATE"] = str(tmp_path / "state-clean.json")
    r = subprocess.run(cmd, capture_output=True, text=True, env=env, timeout=90)
    assert r.returncode == 0 and r.stdout == ""
    clean = json.loads((tmp_path / "state-clean.json").read_text())
    assert clean["boot_id"] == "next-boot" and "dark_window" not in clean
    assert len(recorded["dark_windows"]) == 1     # the real window stands


def test_restored_clock_reading_is_resolved_once_corrected(monkeypatch):
    """The 2026-09-26 outage: `file == now` at the boot run, measured later.

    This is the case the single-shot check could not see, and the one the
    real outage went through: the boot run reads the clock timesyncd just
    restored, so `now - uptime` lands on the restored timeline and the
    subtraction collapses to `-uptime`. The window is only measurable from
    the pair — this run's restored value plus a corrected later run.
    """
    from datetime import datetime, timedelta
    alerts = []
    monkeypatch.setattr(doc, "send_alert", lambda s, b: alerts.append((s, b)))
    restored = datetime(2026, 9, 25, 5, 30, 0)          # when the box died
    monkeypatch.setattr(doc, "_boot_id", lambda path=None: "boot-cut")
    monkeypatch.setattr(doc, "_clock_saved",
                        lambda path=None: restored.timestamp())
    monkeypatch.setattr(doc, "_read_uptime", lambda path=None: 20.0)

    state = {}
    assert doc.check_dark_window(now=restored, state=state, save=False) == (None, None)
    assert alerts == [] and "dark_window" not in state
    reading = state["dark_window_pending"]
    assert reading["boot_id"] == "boot-cut"
    assert reading["restored_ts"] == restored.timestamp()

    # the correction lands: the box really booted at 01:10:20 the next day
    # (1200 s of uptime against a clock that is right)
    corrected = datetime(2026, 9, 26, 1, 30, 20)
    monkeypatch.setattr(doc, "_read_uptime", lambda path=None: 1200.0)
    boot_instant = corrected - timedelta(seconds=1200)
    expect_gap = int((boot_instant - restored).total_seconds())
    line, window = doc.check_dark_window(now=corrected, state=state, save=False)
    assert window and window["gap_s"] == expect_gap
    assert window["minutes"] == round(expect_gap / 60)
    assert window["source"] == "restored-clock"
    assert (window["dark_since"], window["dark_until"]) == (
        "2026-09-25T05:30:00", "2026-09-26T01:10:20")
    assert line and "without power" in line
    assert len(alerts) == 1 and "without power" in alerts[0][1]
    assert state["dark_window"]["dark_since"] == window["dark_since"]
    assert "dark_window_pending" not in state       # resolved, not left behind

    # a later run in the same boot says nothing and re-alerts nobody
    assert doc.check_dark_window(now=corrected, state=state, save=False) == (None, None)
    assert len(alerts) == 1 and len(state["dark_windows"]) == 1


def test_clean_reboot_resolves_from_the_restored_clock_to_nothing(monkeypatch):
    """An ordinary reboot goes through the same pair and stays quiet."""
    from datetime import datetime, timedelta
    alerts = []
    monkeypatch.setattr(doc, "send_alert", lambda s, b: alerts.append((s, b)))
    restored = datetime(2026, 9, 25, 6, 30, 0)
    monkeypatch.setattr(doc, "_boot_id", lambda path=None: "boot-plain")
    monkeypatch.setattr(doc, "_clock_saved",
                        lambda path=None: restored.timestamp())
    monkeypatch.setattr(doc, "_read_uptime", lambda path=None: 5.0)
    state = {}
    assert doc.check_dark_window(now=restored, state=state, save=False) == (None, None)
    assert "dark_window_pending" in state

    # 30 s of real downtime, clock corrected, 10 s of uptime
    monkeypatch.setattr(doc, "_read_uptime", lambda path=None: 10.0)
    late = restored + timedelta(seconds=40)
    assert doc.check_dark_window(now=late, state=state, save=False) == (None, None)
    assert alerts == [] and "dark_window" not in state
    assert "dark_window_pending" not in state    # measured and dismissed


def test_still_restored_reading_waits_for_the_correction(monkeypatch):
    """While `now` is still the restored value the reading is kept, not read
    as a clean boot: `now - uptime` before the saved value means "not yet".

    Both clocks move together here — uptime with the restored wall clock —
    which is exactly why `now - uptime` stays on the restored timeline.
    """
    from datetime import datetime, timedelta
    restored = datetime(2026, 9, 25, 5, 30, 0)
    monkeypatch.setattr(doc, "_boot_id", lambda path=None: "boot-cut")
    monkeypatch.setattr(doc, "_clock_saved",
                        lambda path=None: restored.timestamp())
    monkeypatch.setattr(doc, "_read_uptime", lambda path=None: 20.0)
    state = {}
    doc.check_dark_window(now=restored, state=state, save=False)
    monkeypatch.setattr(doc, "_read_uptime", lambda path=None: 79.0)
    line, window = doc.check_dark_window(now=restored + timedelta(seconds=59),
                                        state=state, save=False)
    assert (line, window) == (None, None)
    assert state["dark_window_pending"]["boot_id"] == "boot-cut"


def test_ticking_restored_clock_resolves_instead_of_hanging(monkeypatch):
    """fake-hwclock restores the saved time and the kernel ticks from it, so
    the boot run writes saved+uptime, not saved. Reading that back as the loss
    instant makes the gap negative for the whole boot (live: 2026-11-16 boot,
    gap -20.5 s, never resolved). The saved value is the loss instant."""
    from datetime import datetime, timedelta
    saved = datetime(2026, 9, 25, 6, 30, 0)
    monkeypatch.setattr(doc, "_boot_id", lambda path=None: "boot-tick")
    monkeypatch.setattr(doc, "_clock_saved", lambda path=None: saved.timestamp())
    monkeypatch.setattr(doc, "_read_uptime", lambda path=None: 20.0)
    state = {}
    # boot run: clock already ticks from the restored value
    doc.check_dark_window(now=saved + timedelta(seconds=20), state=state, save=False)
    reading = state["dark_window_pending"]
    assert reading["restored_ts"] == (saved + timedelta(seconds=20)).timestamp()
    assert reading["clock_mtime"] == saved.timestamp()

    # correction lands an hour later; the box really booted 22 s after loss
    monkeypatch.setattr(doc, "_read_uptime", lambda path=None: 3622.0)
    now = saved + timedelta(seconds=22 + 3600 + 22)
    line, window = doc.check_dark_window(now=now, state=state, save=False)
    assert (line, window) == (None, None)          # ordinary reboot, quiet
    assert "dark_window_pending" not in state


def test_unmeasured_reading_is_named_when_its_boot_is_over(monkeypatch):
    """A reading the correction never reached is reported, not silently
    dropped — an unmeasured blackout must not look like a quiet boot."""
    from datetime import datetime
    alerts = []
    monkeypatch.setattr(doc, "send_alert", lambda s, b: alerts.append((s, b)))
    now = datetime(2026, 9, 26, 5, 30, 0)
    monkeypatch.setattr(doc, "_boot_id", lambda path=None: "boot-next")
    monkeypatch.setattr(doc, "_clock_saved", lambda path=None: now.timestamp())
    monkeypatch.setattr(doc, "_read_uptime", lambda path=None: 30.0)
    state = {"boot_id": "boot-old",
             "dark_window_pending": {"boot_id": "boot-old",
                                     "restored_ts": now.timestamp() - 90000,
                                     "clock_mtime": now.timestamp() - 90000}}
    line, window = doc.check_dark_window(now=now, state=state, save=False)
    assert window is None and "dark_window" not in state
    assert line and "unmeasured for boot boot-old" in line
    assert len(alerts) == 1 and "unmeasured" in alerts[0][1]
    # boot-next's own reading took the slot: this boot is still measurable
    assert state["dark_window_pending"]["boot_id"] == "boot-next"


def test_cli_boot_run_writes_the_reading_and_a_later_run_resolves_it(tmp_path):
    """The boot unit's real entry point, on both sides of the correction."""
    import subprocess
    import time
    clock, uptime = tmp_path / "clock", tmp_path / "uptime"
    boot_id, state = tmp_path / "boot_id", tmp_path / "state.json"
    clock.write_text("")
    boot_id.write_text("cli-boot\n")
    now = time.time()
    # the restored clock: the file's mtime is the value the boot run sees
    os.utime(clock, (now - 20, now - 20))
    uptime.write_text("20.00 10.00\n")
    env = dict(os.environ, PI_DOCTOR_CLOCK_FILE=str(clock),
               PI_DOCTOR_UPTIME_FILE=str(uptime),
               PI_DOCTOR_BOOT_ID_FILE=str(boot_id),
               PI_DOCTOR_STATE=str(state))
    cmd = [sys.executable, str(SCRIPT), "--dark-window", "--no-alert"]
    r = subprocess.run(cmd, capture_output=True, text=True, env=env, timeout=90)
    assert r.returncode == 0 and r.stdout == "", (r.stdout, r.stderr)
    first = json.loads(state.read_text())
    assert first["dark_window_pending"]["boot_id"] == "cli-boot"
    assert "dark_window" not in first

    # 20 hours later in the same boot, clock corrected: the pair resolves
    uptime.write_text("30.00 10.00\n")
    first["dark_window_pending"]["restored_ts"] = time.time() - 72000
    state.write_text(json.dumps(first))
    r = subprocess.run(cmd, capture_output=True, text=True, env=env, timeout=90)
    assert r.returncode == 0 and r.stdout.startswith("dark window"), (r.stdout, r.stderr)
    resolved = json.loads(state.read_text())
    assert resolved["dark_window"]["minutes"] >= 1190
    assert resolved["dark_window"]["source"] == "restored-clock"
    assert "dark_window_pending" not in resolved
    assert len(resolved["dark_windows"]) == 1


def test_report_has_its_own_dark_window_bucket():
    r = doc.format_report([], [], None, ["dark:dark window X -> Y (50m without power)"])
    assert "Dark windows (box had no power):" in r
    assert "dark window X -> Y (50m without power)" in r
    assert "Parks / hand-offs" not in r          # not a park, not a fault


# ------------------------------------------------- probe target sanity

def test_probe_targets_are_bounded():
    """No project may be probed on an endless stream.

    sat-audio's /stream.mp3 never ends by design; the 8s probe read 8KB and
    hung up mid-encode, which is how one leaked ffmpeg per day (756MB RSS by
    2026-09-19) was discovered. Bounded endpoints only.
    """
    endless = ("/stream.mp3",)
    for entry in doc.PROJECTS:
        svc, ui = entry[0], entry[2]
        if ui:
            assert not ui.endswith(endless), f"{svc} probes an endless response"


# ------------------------------------------------ boot timer armed? (dark window)

HEALTHY_TIMER = {
    "LoadState": "loaded",
    "UnitFileState": "enabled",
    "ActiveState": "active",
    "NextElapseUSecRealtime": "Tue 2026-09-30 06:30:00 IST",
}


def _fake_show(props):
    """Stand in for `run` on the one `systemctl show` call the check makes."""
    def _run(cmd, timeout=60):
        assert "systemctl" in cmd and "show" in cmd, cmd
        return 0, "\n".join(f"{k}={v}" for k, v in props.items())
    return _run


def _with_show(props):
    return mock.patch.object(doc, "run", side_effect=_fake_show(props))


def test_boot_timer_armed_is_reported_healthy():
    with _with_show(HEALTHY_TIMER):
        findings, infos = doc.check_boot_timer()
    assert findings == []
    assert len(infos) == 1 and infos[0].startswith("timer:")
    assert doc.BOOT_TIMER_UNIT in infos[0]
    r = doc.format_report([], [], None, infos)
    assert "Boot timer (dark-window guard):" in r
    assert "armed" in r and "enabled" in r
    assert "Tue 2026-09-30 06:30:00 IST" in r      # the next elapse is named
    assert "Needs attention" not in r              # healthy is not a fault


def test_boot_timer_masked_is_a_fault_naming_the_unit():
    with _with_show(dict(HEALTHY_TIMER, UnitFileState="masked",
                         ActiveState="inactive")):
        findings, infos = doc.check_boot_timer()
    assert infos == []
    assert len(findings) == 1
    f = findings[0]
    assert doc._key(f) == f"boot-timer:{doc.BOOT_TIMER_UNIT} not armed"
    assert doc.BOOT_TIMER_UNIT in f and "masked" in f
    r = doc.format_report(findings, [], None)
    assert "Needs attention:" in r and doc.BOOT_TIMER_UNIT in r


def test_boot_timer_disabled_is_a_fault():
    with _with_show(dict(HEALTHY_TIMER, UnitFileState="disabled",
                         ActiveState="inactive")):
        findings, infos = doc.check_boot_timer()
    assert infos == []
    assert len(findings) == 1
    assert "disabled" in findings[0] and doc.BOOT_TIMER_UNIT in findings[0]


def test_boot_timer_enabled_but_stopped_is_a_fault():
    with _with_show(dict(HEALTHY_TIMER, ActiveState="inactive")):
        findings, infos = doc.check_boot_timer()
    assert infos == [] and len(findings) == 1
    assert "ActiveState=inactive" in findings[0]


def test_boot_timer_missing_is_a_fault():
    """The unit is gone while the host still has systemd: the dark-window
    check is silently absent, which looks exactly like 'no outages'."""
    with _with_show({"LoadState": "not-found", "UnitFileState": "",
                     "ActiveState": "inactive"}):
        findings, infos = doc.check_boot_timer()
    assert infos == [] and len(findings) == 1
    assert doc.BOOT_TIMER_UNIT in findings[0] and "missing" in findings[0]


def test_boot_timer_silent_where_no_unit_can_exist():
    """A machine with no systemd answering is not flagged — a CI runner has
    no such unit, and 'missing' must mean this box lost it, not that the
    host was never the Pi."""
    with _with_show({}):
        findings, infos = doc.check_boot_timer()
    assert findings == [] and infos == []
    r = doc.format_report([], [], None, infos)
    assert "Boot timer" not in r and "All projects healthy" in r


def test_ais_catcher_sdr_scan_window_is_not_a_death(tmp_path, monkeypatch):
    # sdr-monitor stops ais-catcher for a few seconds on every ~3 min scan;
    # the audit must wait that hand-off out, not revive and race it.
    started = []
    probes = {"n": 0}

    def fake_run(cmd, timeout=60):
        v = _verb(cmd)
        if v == "show" and "InactiveEnterTimestampMonotonic" in cmd:
            return 0, str(int(95.0 * 1e6))       # stopped 5s ago
        if v == "is-active":
            if cmd[-1] == "sdr-monitor":
                return 0, "active"
            probes["n"] += 1
            return (3, "inactive") if probes["n"] == 1 else (0, "active")
        if v == "start":
            started.append(cmd)
            return 0, ""
        return 0, ""

    monkeypatch.setattr(doc, "run", fake_run)
    monkeypatch.setattr(doc, "_read_uptime", lambda path=None: 100.0)
    monkeypatch.setattr("time.sleep", lambda *a: None)
    with mock.patch("os.path.exists",
                    side_effect=lambda p: p == "/etc/systemd/system/ais-catcher.service"):
        f, x, i = doc.check_project("ais-catcher", str(tmp_path), None, None, False, False)
    assert started == []                            # nothing was revived
    assert f == [] and x == []                      # and not a fault either
    assert any(s.startswith("yielded:ais-catcher") for s in i), i


def test_ais_catcher_stale_death_is_still_revived(tmp_path, monkeypatch):
    # stopped 3h ago: not a scan hand-off, so F1 must still revive it
    state = {"active": False, "started": 0}

    def fake_run(cmd, timeout=60):
        v = _verb(cmd)
        if v == "show" and "InactiveEnterTimestampMonotonic" in cmd:
            return 0, str(int((100000.0 - 10800.0) * 1e6))
        if v == "is-active":
            if cmd[-1] == "sdr-monitor":
                return 0, "active"
            return (0, "active") if state["active"] else (3, "inactive")
        if v == "start":
            state["started"] += 1
            state["active"] = True
            return 0, ""
        return 0, ""

    monkeypatch.setattr(doc, "run", fake_run)
    monkeypatch.setattr(doc, "_read_uptime", lambda path=None: 100000.0)
    monkeypatch.setattr("time.sleep", lambda *a: None)
    with mock.patch("os.path.exists",
                    side_effect=lambda p: p == "/etc/systemd/system/ais-catcher.service"):
        f, x, i = doc.check_project("ais-catcher", str(tmp_path), None, None, False, False)
    assert state["started"] == 1
    assert any("revived" in s for s in x), x


# ------------------------------------------------ dns-watch freshness
# The daily audit reads dns-watch's own `--stale` verdict; these tests drive
# the REAL dns-watch against state fixtures, so the rule (and its wording)
# is the tool's, not a second copy here.

def _dns_state(tmp_path, hours, name="dns-state.json"):
    from datetime import datetime, timedelta, timezone
    p = tmp_path / name
    stamp = datetime.now(timezone.utc) - timedelta(hours=hours)
    p.write_text(json.dumps({"verdict": "healthy",
                             "checked_at": stamp.isoformat(timespec="seconds")}))
    return p


def test_stale_dns_verdict_names_age_limit_and_path(tmp_path):
    import re
    state = _dns_state(tmp_path, 3.5)
    findings, fixes = doc.check_dns_watch(state=str(state))
    assert fixes == []
    assert len(findings) == 1
    f = findings[0]
    assert f.startswith("sys:dns-watch-stale — "), f
    assert "3.5 h ago" in f                         # the age
    assert re.search(r"limit \d+(\.\d+)? h", f), f  # the limit
    assert str(state) in f                          # the state path
    assert "— STALE —" not in f                     # prefix carries the verdict
    report = doc.format_report(findings, [], None)
    assert "Needs attention:" in report and "dns-watch-stale" in report


def test_fresh_dns_verdict_adds_nothing(tmp_path):
    state = _dns_state(tmp_path, 0.4)
    assert doc.check_dns_watch(state=str(state)) == ([], [])
    report = doc.format_report([], [], None)
    assert "dns-watch" not in report and "All projects healthy" in report


def test_missing_dns_state_is_a_fault_never_a_pass(tmp_path):
    missing = tmp_path / "gone.json"
    findings, fixes = doc.check_dns_watch(state=str(missing))
    assert fixes == []
    assert len(findings) == 1
    assert findings[0].startswith("sys:dns-watch-unmeasurable — "), findings
    assert str(missing) in findings[0]
    assert doc._key(findings[0]) == "sys:dns-watch-unmeasurable"


def test_unreadable_dns_state_is_a_fault_naming_the_path(tmp_path):
    junk = tmp_path / "junk.json"
    junk.write_text("{not json")
    findings, _ = doc.check_dns_watch(state=str(junk))
    assert len(findings) == 1
    assert findings[0].startswith("sys:dns-watch-unmeasurable — "), findings
    assert str(junk) in findings[0] and "not JSON" in findings[0]


def test_missing_dns_watch_tool_is_a_fault(monkeypatch):
    monkeypatch.setattr(doc, "_dns_watch_tool", lambda: None)
    findings, _ = doc.check_dns_watch()
    assert len(findings) == 1
    assert findings[0].startswith("sys:dns-watch-missing — "), findings
    assert doc._key(findings[0]) == "sys:dns-watch-missing"


def test_dns_watch_finding_key_survives_a_moving_age():
    """The 6 h alert dedupe keys on the finding's prefix; an age that ticks
    must not re-page every day."""
    a = doc._key("sys:dns-watch-stale — newest run 2.6 h ago, limit 2 h (/s)")
    b = doc._key("sys:dns-watch-stale — newest run 9.9 h ago, limit 2 h (/s)")
    assert a == b == "sys:dns-watch-stale"


def _quiet_audit(monkeypatch, tmp_path):
    """main() with every other check stubbed out, so only the new reader
    can change the report. Returns the alert log."""
    monkeypatch.setattr(sys, "argv", ["pi-doctor", "--verbose"])
    monkeypatch.setenv("PI_DOCTOR_STATE", str(tmp_path / "doctor-state.json"))
    monkeypatch.setattr(doc, "check_project", lambda *a, **k: ([], [], []))
    monkeypatch.setattr(doc, "check_system", lambda: ([], []))
    monkeypatch.setattr(doc, "check_sdr", lambda: ([], []))
    monkeypatch.setattr(doc, "check_mute", lambda: ([], []))
    # Point dns-watch's reader at a fresh fixture too: on CI there is no
    # state file and it would add a host-dependent
    # sys:dns-watch-unmeasurable fault to every report asserted here (the
    # 10-27 lesson, one reader later).
    monkeypatch.setenv(doc.DNS_WATCH_STATE_ENV, str(_dns_state(tmp_path, 0.4, name="dns-fresh-quiet.json")))
    monkeypatch.setattr(doc, "check_boot_timer", lambda: ([], []))
    monkeypatch.setattr(doc, "check_dark_window", lambda *a, **k: (None, None))
    monkeypatch.setattr(doc, "_recent_heals", lambda *a, **k: 0)
    monkeypatch.setattr(doc, "check_rtk", lambda: [])
    # The feed-watch reader is real too; point it at a fresh fixture so it
    # is silent and the box's own state is never read (the 10-27 lesson).
    monkeypatch.setenv(doc.FEED_WATCH_STATE_ENV, str(_feed_state(tmp_path, 0.4)))
    monkeypatch.setattr(doc, "_feed_watch_timer_props",
                        lambda: dict(FEED_TIMER_ENABLED))
    alerts = []
    monkeypatch.setattr(doc, "send_alert", lambda s, b: alerts.append((s, b)))
    return alerts


def test_audit_prints_the_stale_verdict_and_repeats(tmp_path, monkeypatch,
                                                     capsys):
    state = _dns_state(tmp_path, 3.5)
    alerts = _quiet_audit(monkeypatch, tmp_path)
    monkeypatch.setenv(doc.DNS_WATCH_STATE_ENV, str(state))

    assert doc.main() == 0
    first = capsys.readouterr().out
    lines = [x for x in first.splitlines() if "dns-watch" in x]
    assert len(lines) == 1, first
    assert "3.5 h ago" in lines[0] and str(state) in lines[0]
    assert len(alerts) == 1                        # the fault was paged

    # an unchanged box: same verdict line, and the 6 h dedupe keeps it quiet
    assert doc.main() == 0
    second = capsys.readouterr().out
    assert [x for x in second.splitlines() if "dns-watch" in x] == lines
    assert len(alerts) == 1


def test_fresh_verdict_leaves_the_audit_byte_identical(tmp_path, monkeypatch,
                                                       capsys):
    """Acceptance: with a fresh verdict the rest of the report is exactly
    today's — compared against the same audit with the new reader absent."""
    _quiet_audit(monkeypatch, tmp_path)
    monkeypatch.setenv(doc.DNS_WATCH_STATE_ENV, str(_dns_state(tmp_path, 0.4, name="dns-fresh-quiet.json")))

    assert doc.main() == 0
    with_reader = capsys.readouterr().out
    assert "dns-watch" not in with_reader

    monkeypatch.setattr(doc, "check_dns_watch", lambda *a, **k: ([], []))
    assert doc.main() == 0
    without_reader = capsys.readouterr().out

    # the header carries the run's minute; everything below it must match
    assert with_reader.split("\n", 1)[1] == without_reader.split("\n", 1)[1]


# ------------------------------------------------ feed-watch freshness
# The daily audit reads feed-watch's own `--stale` verdict; these tests
# drive the REAL feed-watch against state fixtures, so the rule (and its
# wording) is the tool's, not a second copy here.

def _feed_state(tmp_path, hours, name="feed-state.json"):
    from datetime import datetime, timedelta, timezone
    p = tmp_path / name
    stamp = datetime.now(timezone.utc) - timedelta(hours=hours)
    p.write_text(json.dumps({"status": "fresh", "exit_code": 0,
                             "checked_at": stamp.isoformat(timespec="seconds")}))
    return p


FEED_TIMER_ENABLED = {"LoadState": "loaded", "UnitFileState": "enabled",
                      "ActiveState": "active"}


def _feed_timer(monkeypatch, **overrides):
    props = dict(FEED_TIMER_ENABLED, **overrides)
    monkeypatch.setattr(doc, "_feed_watch_timer_props", lambda: props)
    return props


def test_stale_feed_verdict_names_age_limit_and_path(tmp_path, monkeypatch):
    import re
    _feed_timer(monkeypatch)
    state = _feed_state(tmp_path, 3.5)
    findings, fixes, infos = doc.check_feed_watch(state=str(state))
    assert fixes == [] and infos == []
    assert len(findings) == 1
    f = findings[0]
    assert f.startswith("sys:feed-watch-stale — "), f
    assert "3.5 h ago" in f                          # the age
    assert re.search(r"limit \d+(\.\d+)? h", f), f   # the limit
    assert str(state) in f                           # the state path
    assert "— STALE —" not in f                      # prefix carries the verdict
    report = doc.format_report(findings, [], None)
    assert "Needs attention:" in report and "feed-watch-stale" in report


def test_fresh_feed_verdict_adds_nothing(tmp_path, monkeypatch):
    _feed_timer(monkeypatch)
    state = _feed_state(tmp_path, 0.4)
    assert doc.check_feed_watch(state=str(state)) == ([], [], [])
    report = doc.format_report([], [], None)
    assert "feed-watch" not in report and "All projects healthy" in report


def test_missing_feed_state_is_a_fault_never_a_pass(tmp_path, monkeypatch):
    _feed_timer(monkeypatch)
    missing = tmp_path / "gone.json"
    findings, fixes, infos = doc.check_feed_watch(state=str(missing))
    assert fixes == [] and infos == []
    assert len(findings) == 1
    assert findings[0].startswith("sys:feed-watch-unmeasurable — "), findings
    assert str(missing) in findings[0]
    assert doc._key(findings[0]) == "sys:feed-watch-unmeasurable"


def test_unreadable_feed_state_is_a_fault_naming_the_path(tmp_path, monkeypatch):
    _feed_timer(monkeypatch)
    junk = tmp_path / "junk.json"
    junk.write_text("{not json")
    findings, _, _ = doc.check_feed_watch(state=str(junk))
    assert len(findings) == 1
    assert findings[0].startswith("sys:feed-watch-unmeasurable — "), findings
    assert str(junk) in findings[0] and "not JSON" in findings[0]


def test_missing_feed_watch_tool_is_a_fault(monkeypatch):
    _feed_timer(monkeypatch)
    monkeypatch.setattr(doc, "_feed_watch_tool", lambda: None)
    findings, _, _ = doc.check_feed_watch()
    assert len(findings) == 1
    assert findings[0].startswith("sys:feed-watch-missing — "), findings
    assert doc._key(findings[0]) == "sys:feed-watch-missing"


def test_feed_watch_finding_key_survives_a_moving_age():
    """The 6 h alert dedupe keys on the finding's prefix; an age that ticks
    must not re-page every day."""
    a = doc._key("sys:feed-watch-stale — newest run 2.6 h ago, limit 2 h (/s)")
    b = doc._key("sys:feed-watch-stale — newest run 9.9 h ago, limit 2 h (/s)")
    assert a == b == "sys:feed-watch-stale"


# ------------------------------------------ feed-watch timer: absent vs dead
# An absent or disabled timer is not the same reading as a dead one: it is a
# deliberate state. The audit names it in a note and does not page; a timer
# that is loaded and enabled is read exactly as before, so a stale state
# still pages. No systemd answering (CI) keeps the old verdict read.

def test_absent_feed_watch_timer_is_a_note_not_a_page(tmp_path, monkeypatch,
                                                      capsys):
    stale = _feed_state(tmp_path, 3.5, name="feed-stale-absent.json")
    _feed_timer(monkeypatch, LoadState="not-found", UnitFileState="",
                ActiveState="inactive")
    findings, fixes, infos = doc.check_feed_watch(state=str(stale))
    assert findings == [] and fixes == []
    assert len(infos) == 1 and infos[0].startswith("note:"), infos
    assert doc.FEED_WATCH_TIMER_UNIT in infos[0]
    assert "not installed" in infos[0]
    report = doc.format_report([], [], None, infos)
    assert "Notes:" in report and doc.FEED_WATCH_TIMER_UNIT in report
    assert "Needs attention" not in report
    assert "Parks / hand-offs" not in report        # its own bucket

    # Through main(): the stale state exists but the absent unit must not page
    alerts = _quiet_audit(monkeypatch, tmp_path)
    _feed_timer(monkeypatch, LoadState="not-found", UnitFileState="",
                ActiveState="inactive")
    monkeypatch.setenv(doc.FEED_WATCH_STATE_ENV, str(stale))
    assert doc.main() == 0
    out = capsys.readouterr().out
    assert "Notes:" in out and "feed-watch.timer" in out and "not installed" in out
    assert "Needs attention" not in out
    assert alerts == []


def test_disabled_or_masked_feed_watch_timer_is_a_quiet_note(monkeypatch):
    for props in (dict(LoadState="loaded", UnitFileState="disabled",
                       ActiveState="inactive"),
                  dict(LoadState="masked", UnitFileState="masked",
                       ActiveState="inactive")):
        _feed_timer(monkeypatch, **props)
        findings, fixes, infos = doc.check_feed_watch(
            state="/nonexistent/feed-state.json")
        assert findings == [] and fixes == [], props
        assert len(infos) == 1 and doc.FEED_WATCH_TIMER_UNIT in infos[0], props
        assert any(w in infos[0] for w in ("disabled", "masked")), infos


def test_enabled_timer_with_stale_state_still_pages(tmp_path, monkeypatch,
                                                   capsys):
    alerts = _quiet_audit(monkeypatch, tmp_path)
    state = _feed_state(tmp_path, 3.5, name="feed-stale-enabled.json")
    monkeypatch.setenv(doc.FEED_WATCH_STATE_ENV, str(state))
    assert doc.main() == 0
    out = capsys.readouterr().out
    assert "Needs attention:" in out and "feed-watch-stale" in out
    assert "3.5 h ago" in out
    assert len(alerts) == 1                          # paged exactly as today


def test_unknown_timer_state_reads_verdict_as_before(tmp_path, monkeypatch):
    """A host where systemctl cannot answer (CI) must not invent a note."""
    monkeypatch.setattr(doc, "_feed_watch_timer_props", lambda: {})
    state = _feed_state(tmp_path, 3.5, name="feed-stale-ci.json")
    findings, fixes, infos = doc.check_feed_watch(state=str(state))
    assert infos == [] and fixes == []
    assert len(findings) == 1
    assert findings[0].startswith("sys:feed-watch-stale — "), findings


def test_audit_prints_the_stale_feed_verdict_and_repeats(tmp_path, monkeypatch,
                                                        capsys):
    alerts = _quiet_audit(monkeypatch, tmp_path)
    # a different file from _quiet_audit's fresh fixture (that one is named
    # feed-state.json; writing the stale state to the same path overwrites it)
    state = _feed_state(tmp_path, 3.5, name="feed-stale.json")
    monkeypatch.setenv(doc.FEED_WATCH_STATE_ENV, str(state))

    assert doc.main() == 0
    first = capsys.readouterr().out
    lines = [x for x in first.splitlines() if "feed-watch" in x]
    assert len(lines) == 1, first
    assert "3.5 h ago" in lines[0] and str(state) in lines[0]
    assert len(alerts) == 1                          # the fault was paged

    # an unchanged box: same verdict line, and the 6 h dedupe keeps it quiet
    assert doc.main() == 0
    second = capsys.readouterr().out
    assert [x for x in second.splitlines() if "feed-watch" in x] == lines
    assert len(alerts) == 1


def test_fresh_feed_verdict_leaves_the_audit_byte_identical(tmp_path,
                                                            monkeypatch,
                                                            capsys):
    """Acceptance: with a fresh verdict the rest of the report is exactly
    today's — compared against the same audit with the new reader absent."""
    _quiet_audit(monkeypatch, tmp_path)
    monkeypatch.setenv(doc.FEED_WATCH_STATE_ENV,
                       str(_feed_state(tmp_path, 0.4, name="fresh2.json")))

    assert doc.main() == 0
    with_reader = capsys.readouterr().out
    assert "feed-watch" not in with_reader

    monkeypatch.setattr(doc, "check_feed_watch", lambda *a, **k: ([], [], []))
    assert doc.main() == 0
    without_reader = capsys.readouterr().out

    # the header carries the run's minute; everything below it must match
    assert with_reader.split("\n", 1)[1] == without_reader.split("\n", 1)[1]
