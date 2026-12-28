# Layers — one page per operational layer

The unit index ([units.md](units.md)) maps every running unit to its
schedule, config, state and topic; this document explains each layer's
job and how to work with it. Verify commands live in the index. Design
reasoning and the incidents that produced the rules are in
[architecture.md](architecture.md).

## Deploy — pull-based CD with rollback

Every service deploys itself; there are no self-hosted runners (on a
public repo a fork PR is attacker-controlled workflow input). Each
service repo carries `deploy/deploy.sh` (generated from
`templates/deploy.sh`) and a `*-deploy.timer` firing every 3 minutes.
Contract: fetch `origin/main`, fast-forward only on a clean tree (never
merge/reset dirty); when `.deployed_commit` differs from HEAD, gate on
byte-compile + import with the project venv *before* any restart;
restart, health-check ≤ 30 s; on failure roll back to the previous
commit and record `.deploy_failed` so a bad commit is never retried
until something newer lands. A deploy is idempotent.

## Action pins — what CI actually executes

`action-pins` reads every `*.yml`/`*.yaml` under `.github/workflows`,
prints one row per `uses:` with its ref type (`sha`, `tag`, `branch`,
`digest`, `local`) and exits 1 when any ref can move. A major tag like
`@v4` is a pointer its maintainer can retag, so the code running in this
repo's CI can change without a commit here; only a full commit SHA is
immovable. The gate runs in CI (`Action pin audit`) and is report-only
otherwise — no unit, no state, no writes; the one thing it does is refuse
a moving ref. It reads YAML the way YAML reads it: comments, quoted
values, and `uses:`-looking text inside `run: |` blocks are handled, so
the gate neither vouches for a comment nor faults a shell line.

## project-guard — the "no work is lost" engine

Oneshot every 10 minutes. For each code directory under `$HOME` (and
`$HOME/apps/*`): adopt unversioned projects (private GitHub repo,
hygiene `.gitignore` starting from files over 20 MB, standard CI, hard
50 MB gate on staged files, secrets gate on changed paths); push
unpushed commits under their own branch name; snapshot dirty trees to
an `autosave` branch via a private git index — the working tree, real
index and HEAD are never touched. Additive only: it pushes, never
pulls, merges or resets. Log: `~/.local/state/project-guard.log`.

**Adopt deny-list.** Adoption is filtered by an explicit, owner-editable
file — `~/.config/project-guard/deny-list` (override:
`$GUARD_DENY_LIST`), one glob pattern per line, `#` comments allowed,
matched against both the directory's basename and its full path. A
directory the list names is left exactly as it is and reported in one
log line; the report is deduplicated through
`~/.local/state/project-guard-denied.state` so a standing exclusion
costs one line, not one every 10 minutes. The filter applies to
*adoption only*: directories that are already git repos keep going
through push + autosave, and the built-in `EXCLUDE` names (upstream
sources, binary dists) still apply. Read at adopt time, so editing the
file needs no restart.

## pipeline-check — the compliance layer

Hourly Hermes cron job (no-agent). For every project: is it versioned,
does it have a remote, are there unpushed commits, is CI on its newest
commit green — and for services, does the deploy marker match HEAD and
is the deploy timer active. Docs-only repos are exempt until code
arrives. Silent when green; prints alert lines only for problems.
Since the self-healing edition (commit `60044c8`) it also fixes what it
can safely fix on its own; what it cannot, it escalates.

## pi-doctor — the daily deep audit

Daily 07:00 Hermes cron job (agent-driven, so findings get investigated
with the owner's standing approval). Per project: service active and
not flapping, healthz answers, running commit matches `origin/main`
(a drift means the deploy timer itself is broken — re-runs deploy.sh
as the fix), CI green, tree clean. System layer: disk, CPU temp,
memory, failed units, the watchers' own state. Safe fixes are applied
automatically (restart a dead service, re-run a deploy); everything
else escalates. System layer continues with the hourly dns verdict's own
age: `check_dns_watch` runs `dns-watch --stale` and turns 1 (STALE) and 2
(unmeasurable) into findings naming the age, the limit and the state path —
a stopped dns-watch timer used to look exactly like a quiet night. The
verdict's rule stays in `dns-watch`; the audit only reads it (the tool
probes nothing and writes nothing, so the check is a reader too).
`check_feed_watch` does the same for the hourly devlog-feed pager:
`feed-watch --stale` and the same three verdicts become
`sys:feed-watch-stale` / `sys:feed-watch-unmeasurable` / `sys:feed-watch-missing`
findings, because a stopped feed-watch timer also read as a quiet night.
The timer's own unit state comes first: an absent (`not-found`) or
disabled/masked `feed-watch.timer` is a `note:` in the report's Notes
section and its verdict is not read — "never installed" and "dead" no
longer produce the same unmeasurable page. A loaded, enabled timer is
read exactly as before; a host where systemd cannot answer (CI) keeps the
verdict read.
Deliberate states are *reported, never fixed*: units the
owner parked with `ram-mode focus` (read live from
`~/.local/state/ram-mode/stopped`, so `ram-mode restore` is picked up at
once) and `ais-catcher` idling while a NOAA capture owns the single
RTL-SDR. Revives shell out through `sudo -n` — the doctor runs
unattended, and a bare `systemctl start` of a system unit fails as `ev`
with "Interactive authentication required" (which had quietly disabled
dead-service revival entirely). Alert state lives in `pi-doctor-state.json` (untracked)
so a persistent issue re-alerts at most every few hours. All-green runs
are silent.

## loop-heartbeat — dead-man's switch on the loop

Every 30 minutes. Reads the Hermes cron jobs' durable execution history
(`hermes cron list`/`runs`) and alerts on missed schedules, failure
streaks, zombie "running" entries, vanished jobs, plus optional
systemd service/timer staleness. Deduped with recovery notices; silent
when green. Config `/etc/loop-heartbeat.conf` keeps the alert target
and second channel (WhatsApp + ntfy `loop-heartbeat` topic) out of the
public repo. Poll-based by design: it watches the loop from outside.

## feed-fresh and feed-watch — the devlog's heartbeat tripwire

Hourly. Fetches the published feed, reads the newest **item's** date
(never `lastBuildDate` — a generator can rebuild a feed around a dead
post), and fails the unit when the newest post is older than 36 hours,
printing one line that names the hours since the last post and the
limit. Stateless on purpose: no state file, no cache, no dedupe, so the
verdict cannot be silenced by a stale file — the only trace is the line,
and the failed unit is the signal pi-doctor's `sys:failed-unit` finding
picks up in the daily audit. Exit 0 fresh, 1 stale, 2 unmeasurable (a
feed nobody can fetch or date is never a pass).

`feed-watch` is the paging half — the dns-watch pattern over the same
probe: hourly, it runs `feed-fresh` once (forwarding its source/clock
flags verbatim; with none of them the probe runs exactly as the
feed-fresh timer runs it, its output passing through byte-identically)
and **pages one ntfy message only when the verdict changes** — the
stale page names the measured age, the clear page says the feed is
back, and a standing failure is one message, not one an hour. The first
fresh run on an empty state is silent; the first broken one pages —
which is the whole point: the 2026-11-29 → 2026-12-18 devlog blackout
printed `STALE — … 491.1 h old` to the journal every hour for twenty
days, and the exit-1 verdict had nowhere to go. Its writes are
`~/.local/state/feed-watch/state.json` (last verdict, since,
`checked_at` — the edge trigger) and the page ledger `pages.log` beside
it — **one line per published page** (timestamp, verdict word, exit
code, measured age) under feed-watch's own verdict words, rotating to
`.1` at the cap; `feed-watch --history` reads both and writes nothing.
The feed-fresh timer is untouched: it keeps failing on a stale feed for
pi-doctor to name — feed-watch is the fast path beside it, not a
replacement. Since the page ledger records *pages*, a quiet night is
byte-identical to a dead timer, so like dns-watch it has its own
freshness verdict: `feed-watch --stale` reads the state file's own
`checked_at` and exits **0** fresh, **1** STALE (naming the age, the
limit and the state path) or **2** unmeasurable (a missing or unreadable
state file names its path; "cannot measure" is never a pass). The limit
is `STALE_AFTER_HOURS` (default 2 h against the hourly timer) or
`--stale-after HOURS`; both readers run no probe and write nothing, and
pi-doctor's daily report runs `--stale` and turns a STALE or
unmeasurable verdict into a named finding (a stopped feed-watch timer no
longer reads as a quiet night), unless the timer unit itself is absent or
disabled — then it is a quiet note, not a page. Config `/etc/feed-watch.conf`
(`templates/feed-watch.conf.example`); without it the unit runs and
fails on a broken verdict but cannot page.

## DNS watching — dns-check and dns-watch

`dns-check` is the read-only verdict: it probes raw-IP endpoints and one
hostname, and names which half broke — **DNS CONFIG BROKEN** (packets
leave, names do not resolve: a resolver problem), **EGRESS BROKEN** (every
raw-IP endpoint fails while names resolve) or **NO EGRESS** (both). The IP
half carries two endpoints on different networks, tried in order and over
two passes: a single address that a route drops is a fallback (the OK line
says `fallback` and names both the endpoint that answered and the one that
failed), a whole failed pass
is the retry the 2026-11-20 overnight pages taught it to make, and only
every endpoint failing both times is EGRESS — so one blackholed address is
not an outage. When the resolver half fails it quotes `/etc/resolv.conf`
and marks the header-only file that caused the 2026-11-16 outage
(`docs/incidents/2026-11-16-dns-outage.md`), where NetworkManager wrote a
nameserver-less file from a manual profile with an empty `ipv4.dns`. It
prints the recovery commands and runs none of them.

`dns-watch` is the timer half: hourly, it runs `dns-check` once and
**pages one ntfy message only when the verdict changes** — a standing
failure is one message, not one an hour, and a recovery gets its own
"healthy" page. The first healthy run on an empty state is silent (a
fresh install is not news); the first broken one pages. Its writes are
`~/.local/state/dns-watch/state.json`, written atomically, and the page
ledger `pages.log` beside it — **one line per page** (timestamp, verdict,
exit code, whether the probe's retry was used), rotating to `pages.log.1`
at `LEDGER_MAX_LINES` (default 2000) so it never grows without limit.
A fallback used to leave no trace at all (the verdict did not change, so
there was no page and no line), so beside it sits a second ledger,
`fallbacks.log` — **one line per run that reached its OK through a later
endpoint**, naming the endpoint(s) that failed and the one that answered,
under the same cap and rotation. A fallback still changes no verdict, so
the run of them lives in `state.json`: `dns-watch` counts consecutive
fallbacks to the *same* endpoint and pages once when the count reaches
`FALLBACK_STREAK_PAGES_AT` (default 3) — the third hour of "the primary
is dead and something is covering for it" is a finding, the first is a
route flap. The page names the endpoint, the count and the endpoint that
answered; later runs in the same streak stay silent, and any run that
reaches its OK through no fallback clears the count, so a repair resets it
with no state edit. That page lands in `pages.log` under the verdict word
`fallback-streak`, so the page count stays true without a reader
mistaking it for a changed probe. `dns-watch --history` prints the last
24 h of both, oldest first, then one count per kind and the current
fallback streak (read from the state, so an ended streak shows as none),
reading both generations, and exits 0 on an empty ledger — so "it flapped
four times overnight" and "it leaned on the second endpoint twice" are
lists, not a
`pages` counter. Since the page ledger records
*pages*, a quiet night is byte-identical to a timer that stopped firing, so
`--history` also prints the newest run's own `checked_at` age, and
`dns-watch --stale` turns that age into one line and one exit code — 0
fresh, 1 STALE, 2 unmeasurable (a missing or unreadable state file names
its path; "cannot measure" is not a pass), limit `STALE_AFTER_HOURS`
(default 2 h against the hourly timer) or `--stale-after HOURS`. Both
readers run no probe and write nothing, so the morning audit can call
`--stale` cheaply — and it does: `pi-doctor`'s daily report runs it and
turns a STALE or unmeasurable verdict into a finding naming the age, the
limit and the state path (a stopped timer no longer reads as a quiet
night). `--dry-run` publishes and writes neither file. The
unit's exit code is dns-check's verdict
(1/2/3 when broken) or 4 when the probe itself could not run, so the
daily pi-doctor audit also names a broken box even if the page is muted
or unconfigured. Paging needs `/etc/dns-watch.conf`
(`templates/dns-watch.conf.example`); without it the verdict still runs
and still fails — it just cannot page.

## Notifications & mute — ntfy backbone and the kill switch

Self-hosted ntfy (Debian package) on the tailnet only (`:6839`),
`auth-default-access: deny-all`, a write-only `publisher` user and a
read-only `subscriber` user, tokens in `/etc/ntfy/tokens/`. One topic
per job (`radar`, `loop-heartbeat`, `backups`, `releases`, `services`,
`chaos`). Scripts publish through the bundled `ntfy-notify` helper
(config `/etc/ntfy-notify.conf`). Every publisher routes through
`ntfy_lib.py`, which sanitises timeouts centrally (None/0/negative →
15 s, so a dead server delays a job by seconds, never hangs it) and
implements the **global mute**: one variable suppresses every topic
without touching the network, counts as delivered so jobs keep
flowing, fails open, and pi-doctor's daily audit reports a standing
mute so the box can't be silenced forever. Runbook:
[notifications.md](notifications.md).

## Backup — pi-backup and the weekly restore drill

Daily 03:30: borg create + prune (7 daily / 4 weekly / 6 monthly) of
the `/etc` state git cannot hold (ntfy server config + user db, loop
configs, units). Passphrase and ntfy keys live in `/etc/pi-backup.conf`
(600, root-only, never committed). Weekly Sunday 05:30 **restore
drill**: extract a fresh archive and byte-compare (sha256, sampled)
against the live sources — PASS/FAIL published to the `backups` topic.
Repo is `/var/backups/pi-borg` (on SD until USB storage is attached;
runbook: [backups.md](backups.md)).

## Release watching — release-watch

Twice daily (10:12 / 22:12). Polls the GitHub releases API of every
piece of software this machine runs (plus optional sha256 page watches
for sources without an API). First observation is a baseline, not an
alert; ONE digest per sweep to the `releases` topic; error-streak
escalation for failing sources. State:
`~/.local/state/release-watch/state.json`.

## Service probing — service-probe

Every 5 minutes. One stdlib probe per long-running thing this box
serves: HTTP probes for the live local dashboards and the public funnel
endpoints, an ntfy self-check, and a hand-built-UDP DNS query for
AdGuardHome. The probe set itself lives in `/etc/service-probe.conf`
(host-local, never committed; `templates/service-probe.conf.example`
shows the shape) — count it live with `service-probe --list` rather
than trusting prose. **Retired endpoints are not probed:** cs2-dashboard,
cs2-tracker and mark-site were retired 2026-09-15 and their probes left
the list in the 2026-09-16 sync, so no scoreboard row can read "down"
forever for a service nobody runs. DOWN is
confirmed only after 2 consecutive failures (anti-flap); recovery
notices carry the downtime duration. Alerts to the `services` topic;
atomic state at `~/.local/state/service-probe/status.json`, which the
portal's Uptime Scoreboard renders (`/api/probes`). Inspect live state:
`service-probe --list`.

## Chaos drills — chaos-drill

Nightly 04:45 (clear of the 03:30 backup, the 04:00 implementer and
the 05:30 drill), one drill per night on date-hashed rotation:
(1) **service-probe-dead-port** — drives the REAL service-probe
pipeline through a shadow copy of the probe config until the probe
flips DOWN and back UP, proving the detection chain end to end with
the live scoreboard untouched; (2) **ntfy-auth** — the backbone must
be fail-closed: anonymous publish DENIED, publisher accepted, receipt
read back via the subscriber token; (3) **probe-timer-alive** —
timezone-proof timer liveness. PASS/FAIL receipt to the `chaos` topic
(inheriting the global mute and timeouts); state at
`~/.local/state/chaos-drill/status.json`, rendered by the portal's
Chaos Drills panel (`/api/chaos`). Inspect: `chaos-drill --list`.
