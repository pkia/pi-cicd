# Unit index — every running unit, its config, timer and topic

The single map of the live system: every scheduled unit on the Pi that
this repo owns or drives, one row each, with where its configuration
lives, what state it keeps, and which ntfy topic it publishes to. Keep
this table in sync with reality — `tests/test_units_doc.py` fails if a
unit disappears from the index or a unit file in `systemd/` is not
indexed here.

Legend: **systemd** = timer + oneshot service (unit files in `systemd/`
unless noted); **Hermes cron** = scheduled job defined outside this
repo; **helper** = on-demand command, no unit. Topics are ntfy topics
on the self-hosted server, except *(hermes)* which alerts over the
messaging platform via `hermes send`.

| Unit | Kind | Schedule | Config | State | Topic | Verify |
|---|---|---|---|---|---|---|
| project-guard | systemd | every 10 min | — (scans `$HOME`, `$HOME/apps/*`) | `~/.local/state/project-guard.log` | — (push-only, silent) | `systemctl status project-guard.timer` |
| deploy.sh (per service) | systemd | every 3 min | unit from `templates/deploy.timer`; marker `.deployed_commit` in service repo | `.deployed_commit` / `.deploy_failed` | — | `systemctl list-timers '*deploy*'` |
| pipeline-check | Hermes cron (no-agent) | 01:00 & 13:00 (cron `0 1,13 * * *`) | Hermes job `pipeline-check-wrapper.sh` (execs repo tool by absolute path) | — (prints alerts) | — *(hermes)* | `hermes cron list` |
| PC left-on guard | Hermes cron (no-agent) | hourly at :20 (cron `20 * * * *`) | Hermes job `PC left-on guard` → `~/.hermes/scripts/pc-on-guard.py`; PC-side task `pc-idle-shutdown` (`C:\Users\evand\scripts\pc-idle-shutdown.log`) | `~/.local/state/pc-on-guard/state.json` (reachable_since, last_alert) | `services` | `hermes cron list`; `~/workspace/pc-keep-awake.sh status` |
| pi-doctor | Hermes cron (agent) | daily 06:30 (cron `30 6 * * *`) | Hermes job `pi-doctor daily audit` | `pi-doctor-state.json` (untracked) | — *(hermes, deduped)* | `pi-doctor --verbose` |
| pi-doctor-boot | systemd | 20 s after boot (`OnBootSec`) | `/var/lib/systemd/timesync/clock` + `/proc/uptime` | `pi-doctor-state.json` (`dark_window`, `dark_windows`, `dark_window_pending`) | — *(ntfy, once per window)* | `journalctl -u pi-doctor-boot`; the daily audit reports whether this timer is armed |
| journal-receipt | systemd | every 5 min + 45 s after boot (`OnBootSec`) | this boot's journal — priority ≤ `warning`, ≤ 200 lines | `~/.local/state/journal-receipt/<boot-id>.log` (4 boots kept) | — (the verdict is printed; `NO SHUTDOWN RECORD` is a report, not an alert) | `journal-receipt check`; `journalctl -u journal-receipt` |
| feed-fresh | systemd | hourly (`OnBootSec=5min`, `OnUnitActiveSec=1h`) | none — `--url https://pkia.github.io/feed.xml --max-hours 36` are the unit's own flags | none (stateless by design; the only trace is the line) | — (a stale feed fails the unit, which the daily pi-doctor audit names) | `feed-fresh`; `journalctl -u feed-fresh`; `systemctl status feed-fresh.timer` |
| feed-watch | systemd | hourly (`OnBootSec=7min`, `OnUnitActiveSec=1h`, offset from feed-fresh) | `/etc/feed-watch.conf` — ntfy URL/token/topic, state path, ledger path/cap, probe path, `STALE_AFTER_HOURS` for `--stale`; optional (without it the unit runs and fails on a broken verdict but cannot page) | `~/.local/state/feed-watch/state.json` — last verdict, its since, checked_at; the edge trigger; `pages.log` (beside it) — one line per *published* page (timestamp, verdict word, exit code, measured age), rotating to `.1` at the cap | `services` | `feed-watch -v`; `feed-watch --history` (last 24 h of pages and the newest run's age); `feed-watch --stale` (exit 0 fresh / 1 STALE / 2 unmeasurable); `journalctl -u feed-watch`; `systemctl status feed-watch.timer` |
| dns-watch | systemd | hourly (`OnBootSec=5min`, `OnUnitActiveSec=1h`) | `/etc/dns-watch.conf` — ntfy URL/token/topic, state path, ledger path/cap, probe path; optional (without it the unit runs and fails on a broken verdict but cannot page) | `~/.local/state/dns-watch/state.json` — last verdict, its since, checked_at; the edge trigger; `pages.log` (beside it) — one line per *page*, rotating to `.1` at the cap; `fallbacks.log` beside it — one line per run that used a fallback, naming the failed endpoint; inside the state, the run of consecutive fallbacks to one endpoint (pages once at `FALLBACK_STREAK_PAGES_AT`, default 3) | `services` | `dns-watch -v`; `dns-watch --history` (last 24 h, the newest run's age, and the current fallback streak); `dns-watch --stale` (exit 0 fresh / 1 STALE / 2 unmeasurable); `journalctl -u dns-watch`; `systemctl status dns-watch.timer` |
| loop-heartbeat | systemd | every 30 min | `/etc/loop-heartbeat.conf` | `~/.local/state/loop-heartbeat/` | `loop-heartbeat` (+ WhatsApp) | `loop-heartbeat --dry-run -v` |
| ntfy-notify | helper | on demand | `/etc/ntfy-notify.conf` | — | per-job topic argument | `ntfy-notify -t radar -T test hi` |
| metric-alert | systemd | every 5 min (offset 4 min) | `/etc/metric-alert.conf` (NTFY keys, PROM_URL, RULE lines) | `~/.local/state/metric-alert/` | `services` (edge-triggered) | `metric-alert --list` |
| ntfy server | systemd (Debian package) | always on | `/etc/ntfy/server.yml`, `/etc/ntfy/tokens/` | `~/.local/state/ntfy/` | all topics | `systemctl status ntfy` |
| mission-control | systemd (host-local unit) | always on | `/etc/systemd/system/mission-control.service` (`MC_PORT=8788`, `HERMES_HOME`) | Hermes board under `$HERMES_HOME` | — (read-only Kanban UI) | `systemctl status mission-control` |
| pi-backup | systemd | daily 03:30 | `/etc/pi-backup.conf` (600, root) | borg repo `/var/backups/pi-borg` | `backups` | `systemctl list-timers pi-backup*` |
| pi-backup-drill | systemd | Sun 05:30 | same | same | `backups` | `journalctl -u pi-backup-drill` |
| release-watch | systemd | 10:12 / 22:12 | sources in code | `~/.local/state/release-watch/state.json` | `releases` | `release-watch --list` |
| service-probe | systemd | every 5 min | `/etc/service-probe.conf` (chaos-drill drives a shadow copy) | `~/.local/state/service-probe/status.json` | `services` | `service-probe --list` |
| chaos-drill | systemd | nightly 04:45 | drill manifest in code | `~/.local/state/chaos-drill/status.json` | `chaos` | `chaos-drill --list` |
| ram-mode | helper | on demand (`ram-mode focus` / `restore`) | `~/.config/ram-mode/units.conf` (unit lists, auto-created) | `~/.local/state/ram-mode/stopped` + `ram-mode.log` | — (suspends service-probe rows instead) | `ram-mode status` |

## Notes

- **ram-mode** parks the always-on hobby stack (maritime/AIS/SDR/sat, kiosk
  display, HLTV scraper) so a work session gets the RAM back. It never
  pauses `noaa-scheduler` mid-capture, pauses each app's deploy timer so
  a GitHub poll cannot restart it, and temporarily drops the affected
  service-probe rows so a focus session fires no DOWN/UP alerts. The
  daily pi-doctor audit reads `~/.local/state/ram-mode/stopped` too, so
  it reports parked units instead of "reviving" them. Units in
  a `Restart=always` crash loop are stopped too (`is-active` says "no"
  between respawns while systemd keeps burning CPU), and on restore
  dongle-dependent units stay down while a capture still holds the
  RTL-SDR. An
  `@reboot ram-mode restore` entry in the user crontab puts the probe
  config and timers back if the box reboots while focused.
- **Retired units** are the mirror image of a park: the doctor treats a
  unit the owner `systemctl disable`d as *retired* — it reports
  `retired:<unit>` under "Retired (owner-disabled, not revived)" and
  never starts it. cs2-tracker, cs2-dashboard and mark-site were retired
  on 2026-09-15 (units **and** their deploy timers disabled, code kept),
  and the daily audit used to revive all three every morning. The names
  live in one file, [`retired-units`](../retired-units), read through
  `retired_units.py` by the doctor, the prober and the index tests —
  retiring a unit is one edit, and a name that is retired and still
  listed as live fails CI instead of disagreeing quietly. Dropping a
  probe from `PROBE_HTTP`/`PROBE_DNS` now also prunes its row from the
  scoreboard state, so a retired endpoint stops reading "down" forever.
- **Host-local web services**: mission-control (:8788, the Hermes
  AI-workload Kanban board, `/home/ev/apps/mission-control`) runs from a
  host-local unit in `/etc/systemd/system` — no repo of ours, no deploy
  timer, no probe row. It is indexed above because the loop reads it. The
  portal registry (project-hub `app.py`, `PROJECTS`/`SERVICES`) is the
  sibling list, and the same 2026-09-16 sync dropped its now-dead CS2
  Dashboard card and unit row — a registry that still lists a retired
  service is a card that never comes back.
- **Host-local resource drop-ins** (not tracked here — they live in
  `/etc/systemd/system/*.service.d/`, so editing the parent unit cannot
  lose them): `ais-catcher.service.d/restart-guard.conf` sets
  `RestartPreventExitStatus=255` + `RestartSec=30` +
  `StartLimitIntervalSec=300`/`StartLimitBurst=3`, because losing the
  single RTL-SDR to a satellite pass used to respawn AIS-catcher every
  5s forever (38 restarts on 2026-09-10; the default 10s start-limit
  window is shorter than `RestartSec`, so the limiter never fires).
- **Portal panels** (project-hub) render from the state files above:
  `/api/probes` → Uptime Scoreboard, `/api/chaos` → Chaos Drills panel.
- **Deploy layer**: every service repo carries its own
  `deploy/deploy.sh` (from `templates/`) plus a `*-deploy.timer`. Live
  services today: maritime-dashboard, project-hub, sat-audio, shelfmate,
  book-app, kiosk-home. cs2-dashboard and cs2-tracker (with mark-site)
  were retired 2026-09-15 — code kept, deploy timers disabled.
- **Mute**: every ntfy publisher routes through `ntfy_lib.py` — the
  global kill switch (`ntfy-notify --mute REASON`) suppresses all topics
  above at once; see [notifications.md](notifications.md).
- One page per operational layer: [layers.md](layers.md). The incidents
  that shaped the rules: [architecture.md](architecture.md).
