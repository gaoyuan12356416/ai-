# MoboReels social launch windows

The operator requires FB and X MoboReels template windows to use only
`ads_ai.cdreader_koc_drama.source_publish_time`, including X past windows.
Product-package `deploy_time`, `published_at` and `scheduled_publish_time`
must never supply or substitute a Mobo window time.

## Behavior

- The provider's `YYYY-MM-DD HH:MM:SS` text uses the existing social library's
  Beijing UI clock (`recent_catalog_ids`); parsing is independent of host and
  MySQL timezone. The provider itself does not specify a timezone. This is the
  application comparison convention, not a claim about an upstream contract.
- `0` retains the existing unrestricted-age behavior, including listed stories
  without a launch timestamp. `N` selects `(now-N*86400, now]`; signed `A~B`
  includes both endpoints. Invalid/missing timestamps affect only that story
  when a time filter is enabled. SQL binds text bounds; Python validates dates.
- FB and X Tag future discovery and subsequent readiness checks use the same
  supplier field, institution and project. A future window can find a story
  only if the social catalog already supplies its timestamp. It does not read
  product schedules to predict future entries. Visibility and language remain
  required before selection; waiting rows with initially unknown language are
  resolved from that same provider record.
- FB and X Tag past windows now use that clock. The legacy X ordinary adapter
  supports its existing positive-integer windows instead of rejecting them.
  Its existing input format and the explicit-hit launch-age exception remain.
- Frozen reservations, queues, links, publication receipts, cooldowns, account
  rules, template settings and enable flags are preserved. An unselected old
  waiting plan retains its identities but rechecks the social time; no old
  package timestamp is used as fallback.

## Validation and release

Focused fixtures cover Beijing midnight, interval edges, corrupt/missing dates,
conflicting product times, no product table, provider visibility/language,
time changes, original waiting slots, deduplication, partial progress and the
legacy X adapter. Tests are also run against each staged *actual* runtime,
because the independent selector owners have different composite module trees.
The repository X core is not the deployed X Tag core; do not replace it to make
an unrelated local integration import pass.

`baseline.json` contains non-secret SHA-256 values for the affected live files.
The installer copies the current runtime, changes only the listed modules and
the window help text, verifies scoped tests, saves online SQLite backups, then
uses the established FB owner drain and graceful X selector shutdown paths.
Only the relevant owners restart; the API, X publishers and GPU workers do not.
Affected scheduler states are captured and restored, preserving deliberate pauses.

After the commit is pushed and fetched into a clean CPU checkout:

```sh
python3 scripts/deploy_mobo_social_window.py stage --lane fb --folder /mnt/data-disk/mobo-social-window-20261203/release/fb
python3 scripts/deploy_mobo_social_window.py stage --lane x --folder /mnt/data-disk/mobo-social-window-20261203/release/x-v2
python3 scripts/deploy_mobo_social_window.py stage --lane legacy_x --folder /mnt/data-disk/mobo-social-window-20261203/release/legacy_x
python3 scripts/deploy_mobo_social_window.py apply --lane fb --folder /mnt/data-disk/mobo-social-window-20261203/release/fb
python3 scripts/deploy_mobo_social_window.py apply --lane x --folder /mnt/data-disk/mobo-social-window-20261203/release/x-v2
python3 scripts/deploy_mobo_social_window.py apply --lane legacy_x --folder /mnt/data-disk/mobo-social-window-20261203/release/legacy_x
```

Rollback uses the same script with `rollback` instead of `apply`, per lane.
It restores the previous code pointer and help text, preserving the current
databases, tokens, reservations and receipts. It intentionally reinstates the
old time behavior and is for deployment recovery only. If another release or
source edit has occurred since this release, reconcile it before rollback.
No real test publication or historical replay is part of acceptance.

The completed deployment, exact active folders and recovery commands are in
[`deployment.md`](deployment.md). Do not restage an already active folder.
