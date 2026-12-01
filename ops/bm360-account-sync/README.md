# 360 BM account snapshot

`ads_ai.facebook_bm_360_accounts` contains the current Meta advertising accounts
under **360-Mobimagic**, BM `163392938074395`. It includes the complete paginated
union of `owned_ad_accounts` and `client_ad_accounts`, with no account-status filter.
`bm_id` identifies this containing BM, including accounts shared by another owner.
`account_id` omits `act_`; `account_name` is the live Meta name. `account_status`
stores Meta's raw integer status code, including disabled/closed accounts.
`created_at` is the first insertion time and is retained on subsequent updates;
`updated_at` is the latest complete successful sync time. Both are UTC. These
are table-record timestamps, not the Meta account's original creation time.

The independent systemd timer runs at minute 00 and 30 of every hour (Asia/Shanghai).
It reads the current user 1 Meta token from `kunlunads_dev.ads_facebook_info` through
the existing SQL FIFO gate on port 63350. API requests are GET-only, using v25.0.
Database and Meta credentials stay in server memory and never enter this table.

Only a complete API scan reaches the writer. One transaction upserts the full
snapshot and removes rows absent from this BM's completed scan. API errors preserve
the previous snapshot; write errors roll back the transaction. A lost commit
response is not immediately retried. Replica verification compares every requested
field and the sync timestamp, using port 63350 through the same gate. Only the
explicit destination table is written on port 63353. Deployment-only `create-table`
executes the adjacent reviewed SQL; scheduled `sync` never executes DDL.

## Deployment

Commit/push first, then fetch the exact GitHub commit into a dedicated source
checkout. Verify the data disk mount UUID is
`3e8ac4e8-7770-456d-9e89-2ec5dd405fa8`. Store immutable copies of this directory in
`/mnt/data-disk/bm360-account-sync/releases/<commit>` and activate via `current`.
Save prior unit files, the prior symlink, and version in a timestamped directory
under `deployments/` before activation. Python 3.9 and PyMySQL are already present.

```bash
python3 /mnt/data-disk/bm360-account-sync/current/sync.py preview
python3 /mnt/data-disk/bm360-account-sync/current/sync.py create-table
python3 /mnt/data-disk/bm360-account-sync/current/sync.py sync
systemctl daemon-reload
systemctl enable --now bm360-account-sync.timer
systemctl list-timers bm360-account-sync.timer --no-pager
cat /mnt/data-disk/bm360-account-sync/state/last-success.json
```

Install the two unit files in `/etc/systemd/system`. The initial sync may instead
run through `systemctl start bm360-account-sync.service`, exercising the exact
scheduled entrypoint. No existing business service needs a restart.

## Verification and rollback

```sql
-- Run on the 63350 read-only endpoint.
SELECT account_id, account_name, bm_id, account_status, created_at, updated_at
FROM ads_ai.facebook_bm_360_accounts
ORDER BY account_id;
```

Receipts are in `state/sync-latest.json` and `state/last-success.json`; failures
also appear in `journalctl -u bm360-account-sync.service`. Roll back this initial
installation with `systemctl disable --now bm360-account-sync.timer`, leaving
the last valid table and receipts intact. Allow a running sync to finish; there
are no advertising mutations. For later upgrades, restore the saved `current`
symlink and unit files while this service is inactive, then daemon-reload and
restore the timer's prior state. Do not restore old snapshots over current facts.

The table was explicitly requested by the operator on 2026-12-01. Dropping it is
not required to stop the job; a separately authorized cleanup can use
`DROP TABLE ads_ai.facebook_bm_360_accounts` on 63353 after stopping this timer.
