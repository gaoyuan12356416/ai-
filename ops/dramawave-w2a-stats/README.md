# Account-pool statistics service

Independent loopback HTTP service on port 8850, hourly systemd refresh, and an exact Nginx route. No main-backend imports, restarts, business-table writes, or publishing scheduler changes.

## Source and persistence

- V1.6 TikTok delivery (platform 3): `kunlunads_dev.ads_tiktok_insights`, Campaign level `category=0`, `start_date >= '2026-11-01'`, exact `advertiser_id` in the configured pool. Impression/click/cost are `SUM(show_cnt)`, `SUM(click_cnt)`, `SUM(stat_cost)`. Do not add category 1/2 totals: they represent the same delivery at other reporting levels.
- Google Ads delivery (platform 1) uses `kunlunads_dev.ads_google_insights` by ISO `dt` and exact `account`, including hyphens. Select only Campaign rows (`type=0`, index `td`). Sum impressions and clicks, and convert Google cost from micros to currency units with `ROUND(SUM(cost) * 0.000001, 2)` once per day. Group, ad and asset rows overlap the same campaigns.
- Each private membership key is now the platform number, a colon and the exact original account ID. Both the scope digest and conversion filter use platform-qualified membership. The HTTP reader treats the keys as opaque strings, so its existing snapshot format, JSON contract and authorization are unchanged. This change requires a complete prebuilt history for the new membership before switching the refresh release. Avoid rolling a new scope over old daily rows.
- Installation and revenue remain `SUM(installs)` and `SUM(af_revenue0)` from `kunlunads_dev.ads_custom_source_insight`, `dt >= '2026-11-01'`, exact `(platform, ad_account_id)` in the same pool. All products and pages remain included; the historical `dramawave/2334` URL segments do not filter either source. Source dates and currencies are not converted.
- Each source aggregates by day independently, then platform-specific `UNION ALL` facts are summed for that day. Each refresh window runs in one gated MySQL connection and one explicit repeatable-read, read-only consistent snapshot. There is no raw-fact JOIN, account intersection, positive-spend filter, or revenue loss for accounts without a delivery row. A day present in only one source retains its available metrics. A failed statement discards its complete window and cannot publish partial metrics.
- Configured pool: `648`, verified in `ads_alternative_account_group`; live memberships are non-deleted `ads_alternative_accounts` records. An existing empty pool is successful empty data; a missing/unreadable pool is unavailable.
- Source adapter uses `/usr/local/bin/mysql-gated` on CPU, fixed read-only endpoint `101.32.56.53:63350`, explicit `@@read_only` validation, one connection at a time, bounded waits and SELECT execution. Never bypass the shared SQL gate for this automation.
- Each daily metric statement has a 60-second limit; each complete window has a 500-second gate limit and 580-second outer process limit. Membership reads retain 20 seconds. Gate wait is 60 seconds, with one connection and no immediate retries. TikTok uses the advertiser/date `ads` index with an indexable text predicate plus a byte-exact predicate; custom metrics use `stats_date`. The recent window's last statement remains open-ended from Beijing today, retaining future-dated source rows and midnight consistency; a historical single-day query has an exact upper bound. Integral DECIMAL counts are parsed without floating-point conversion or truncation.
- Source diagnostics record query kind, elapsed time, status and numeric MySQL errors only. They never print SQL, driver stderr, account identities or credentials. A failed logging sink does not block an otherwise successful read.
- HTTP never queries MySQL. SQLite scope hash + snapshot transaction protects complete reads and scope changes. State is `/mnt/data-disk/dramawave-w2a-stats/state`; current release is `/opt/dramawave-w2a-stats/current`.
- The scope hash includes the report policy as well as pool membership. A snapshot from an older product/page/date policy is unavailable until the first successful current-policy refresh; no database rows or credentials are reset for this transition. Date requests entirely before 2026-11-01 return successful empty data once a current snapshot exists.
- `state_dir`, pool ID, token file, CIDRs and trusted proxies are read from `/etc/dramawave-w2a-stats.json` for each request/refresh. Secrets are server-only: `/etc/dramawave-w2a-stats.token` and `/etc/dramawave-w2a-stats.mysql.env`, mode 0600. The dedicated root refresh is required to enter the existing root-owned SQL gate; both services use systemd filesystem hardening.

## Checks

```bash
cd ops/dramawave-w2a-stats
python3 -m unittest -v test_w2a_stats test_source
python3 -m py_compile w2a_stats.py source.py deploy.py
```

Tests exercise actual HTTP and SQLite snapshots, three-source SELECT execution against relational fixtures, reporting-level and raw-join double-count prevention, delivery-only/revenue-only days, scope exclusions, exact AF D0 mapping, money/count precision, CIDR/XFF spoofing, state transitions, failed refresh preservation and source-gate credential handling.

## Refresh timeout repair (2026-11-23)

The former single all-history statement reached MySQL error 3024 at its
240-second execution limit. A warm read also took 226 seconds, leaving little
headroom. Changing only the TikTok index still timed out and was not retained.
The adapter now partitions by day within the same transaction, without changing
the reporting scope, full-history correction policy or atomic snapshot publish.
Verify an isolated full refresh and source totals before activation.

For this source-only release, the HTTP module, report policy, units and Nginx
configuration are unchanged. Back up the current release pointer and live
SQLite using its backup API. Pause only the hourly refresh timer, allow any
active refresh to finish, switch `current` to the fetched GitHub release, then
run the dedicated refresh and restore the timer. The existing HTTP process may
keep running because it only reads the compatible SQLite snapshot. Do not
restart the main API, HTTP service or Nginx for a source-only switch.

Code rollback for this compatible release restores the previous `current`
symlink after the same scoped refresh wait. Keep the newest verified snapshot,
credentials, scope and timer state; do not restore stale data. Use the recorded
release paths and rollback procedure in the deployment manifest.

## Recent refresh and historical reconciliation (2026-12-07)

The daily full-history loop eventually exhausted its 500-second total budget
again, leaving the public snapshot at December 2. The operator approved changing
the refresh frequency: every hour refresh today plus the preceding six Beijing
dates, then reconcile one earlier day. This supersedes hourly full-history
recomputation; all dates and metric/account definitions remain available.

A verified same-policy/member snapshot is required for incremental reuse.
First initialization or changed scope still rebuilds the complete scope. The
recent window commits atomically after membership readback. Historical work
then uses its own read-only transaction and another membership readback before
replacing exactly one day. An empty source day removes its old row. A historical
query failure retains that day's data and cursor without blocking the successful
recent commit. `updated_at` and `stale` describe the recent refresh, not the
freshness of every older date. A long outage's older missing dates are also
filled by rotation; they are never fabricated as zero.

The additive SQLite state columns `history_next_day`, `history_updated_at` and
`history_last_error` expose progress and failure internally. The cursor advances
only after a verified commit and wraps at the recent-window boundary. Thirty
older days take thirty successful hourly cycles. No source MySQL DDL or writes,
extra automation connections, timeout increases or external response fields
are introduced.

For deployment, seed an isolated state directory with the live SQLite backup
API, refresh with the fetched commit and verify recent rows plus preservation of
unqueried history. Stop only the hourly timer for the switch and let any active
refresh finish. Revalidate candidate membership, take another live backup, and
copy the verified candidate through SQLite's backup API under the live refresh
lock. Switch the release pointer and restore the timer. The existing HTTP reader
accepts the additive schema, so it and Nginx require no restart. Roll back only
the release pointer after the same scoped wait; retain the newest verified
snapshot and its additive state, credentials and member facts.

## Refresh failure and freshness alerts (2026-12-07)

`alerts.py` reads the local SQLite snapshot and systemd state only. It does not
query MySQL, refresh data, restart services or change the public response.
`dramawave-w2a-stats-alert.timer` checks every five minutes; the refresh service's
`50-failure-alert.conf` also invokes the checker immediately on a failed run.

- A failed refresh, unreadable/unavailable snapshot, stopped HTTP service or
  snapshot at least 90 minutes old sends a private Feishu alert to the existing
  requester. A stopped hourly timer is covered by the snapshot age check.
- A normal in-progress refresh is not an error solely because its `stale` flag
  is set. A recovery is emitted only after the refresh has finished successfully.
- Historical reconciliation failure is a warning that explicitly states recent
  data remains updated. Escalation to a recent-data failure sends an error alert.
- Repeated checks are silent; an unresolved incident reminds every four hours,
  and full recovery sends once. Durable event IDs, delivery intent and receipts
  are stored under `/mnt/data-disk/dramawave-w2a-stats/alerts` with private modes.
- Credentials stay in the existing server-only Feishu config. The installed
  feishu-bot helper is imported without copying its embedded secret into Git.
  An uncertain delivery is reconciled against chat messages before any retry.
  The same frozen body/UUID may retry only within 55 minutes of first submission,
  within Feishu's documented [one-hour UUID deduplication window](https://open.feishu.cn/document/uAjLw4CM/ukTMukTMukTM/reference/im-v1/message/create?lang=en-US).
  Older uncertain receipts are retained for readback and never blindly resent;
  they do not block new incidents, reminders or recovery notifications.

Run `python3 -m unittest -v test_alerts` for failure, silence detection, warning,
deduplication, restart persistence, recovery and uncertain-delivery coverage.

Deploy alerts independently from the statistics release: commit/push to GitHub,
fetch the exact SHA, and archive this directory into
`/opt/dramawave-w2a-stats-alerts/releases/<SHA>`. Back up the existing alert
config, two alert units, refresh failure drop-in and alert release pointer before
installing. Populate `alerts.config.example.json` as
`/etc/dramawave-w2a-stats-alerts.json` (0600) with the verified private recipient
and installed helper path. Create the alert state directory (0700), switch only
`/opt/dramawave-w2a-stats-alerts/current`, install the two alert units and the
drop-in under `dramawave-w2a-stats-refresh.service.d`, then daemon-reload and
enable/start the alert timer. Do not run the general API installer for an
alert-only change. No API, refresh or Nginx restart is required; the hourly
refresh schedule remains in place.

Acceptance requires a healthy silent production check and an isolated failing
systemd test unit exercising `OnFailure`, a duplicate-suppression check and a
recovery notification. Label test messages clearly and read back both Feishu
message IDs. Keep test state separate from the production snapshot and ledger.

Rollback disables/stops only the new alert timer/checker and restores the saved
alert files, pointer and refresh failure drop-in, followed by daemon-reload.
Restore any previous alert timer state if this was an upgrade. Preserve the
current statistics release, snapshot, hourly timer, credentials and all alert
delivery ledgers. Record the exact backup directory and rollback command with
the deployment receipt.

## Deploy

1. Commit and push only these scoped files to GitHub. Fetch the exact SHA on CPU and archive `ops/dramawave-w2a-stats` into `/opt/dramawave-w2a-stats/releases/<SHA>`; retain `<SHA>` as release identity.
2. Run `/usr/bin/python3 /opt/dramawave-w2a-stats/releases/<SHA>/deploy.py install --release /opt/dramawave-w2a-stats/releases/<SHA>`.
3. The helper verifies the data-disk UUID, backs up only this endpoint's config/units and previous release target, provisions server-only secrets, validates Nginx, starts this service, performs the first refresh, enables the hourly timer and reloads Nginx. It does not restart the main API. Existing secret/config values are preserved on later installations.
4. Read `/healthz` over loopback, verify API access using the token internally without printing it, check external invalid-token rejection and spoofed XFF rejection, and confirm the timer's next trigger plus successful refresh exit code.
5. Deliver the API document and a separate local private token file to the user. Never put the token into GitHub, shell arguments, public documents, or logs.

For the V1.5 migration, first warm an isolated `state_dir` using a private copy of the existing server configuration and the exact staged release. Compare its daily totals with independent source aggregates. Save an online SQLite backup of the live snapshot before installing. The new policy hash makes a V1.4 custom-only snapshot unavailable under V1.5 until its first successful refresh. Initial scope creation rebuilds all available dates since November 1, including the current partial day; subsequent same-scope refreshes use the recent/historical policy above. Read the authenticated public API after installation, and report only that successful snapshot. On rollback use the helper below to regenerate the previous source policy; do not expose V1.5 data under V1.4.

To activate an already verified candidate without a second long query, revalidate current pool membership against its policy/scope hash, call `deploy.backup(release)`, stop only the refresh timer, and let any active refresh finish. Under the live `refresh_lock`, take an online SQLite backup, stop only this dedicated HTTP service, copy the complete candidate using SQLite's backup API, atomically change `current`, and start this HTTP service. Verify V1.5 health and authenticated public data equality with the candidate, then restore the timer's prior active state and record `installed.json` in the backup directory. Units, Nginx routing, token/CIDRs and the main API remain unchanged. If activation fails, restore both the saved database and previous release while this endpoint is stopped. Subsequent standard rollback still uses the helper below.

On 2026-11-06, source metadata confirmed `af_revenue0 DECIMAL(20,2)` and `spend DECIMAL(10,2)`; pool 648 existed with no members, and W2A page 2334 had no source rows. These are dated observations, not permanent business constraints.

## Rollback

The installer prints its exact backup path before activation and records its result in `<backup>/installed.json`. Run:

```bash
/usr/bin/python3 /opt/dramawave-w2a-stats/releases/<SHA>/deploy.py rollback --backup /mnt/data-disk/dramawave-w2a-stats/backups/<timestamp>
```

Rollback waits only for this service's active refresh, restores the previous dedicated configs/units/release, and reloads Nginx. When restoring a running older release, it refreshes using that release before reopening HTTP so a broader snapshot cannot be returned under an older page-limited contract. On first installation it removes the new route/units. Credentials, source database and all other services remain intact; cached aggregates are recomputed, not restored from an old backup.
