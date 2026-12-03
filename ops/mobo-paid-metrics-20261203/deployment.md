# X Mobo paid-effects production acceptance — 2026-12-03

## Deployment

- Code commit: `7d76f6fd14d22e8a2f7a69a5cecea367e86bd310`, pushed before deployment.
- CPU server: `43.166.187.96`; source checkout:
  `/mnt/data-disk/mobo-paid-metrics-20261203/source`.
- Active selector service: `x-tag-auto.service`, PID `3710756` at activation.
- Active runtime: `/mnt/data-disk/mobo-paid-metrics-20261203/release/x/candidate`.
- Previous runtime: `/mnt/data-disk/mobo-social-window-20261203/release/x-v2/candidate`.
- Manifest verified active at `2026-12-03T09:17:18+00:00`
  (`2026-12-03 17:17:18 Asia/Shanghai`). Installed file hashes matched;
  configuration and template flags were unchanged.
- Four Python modules changed. The reused installer retained identical static
  HTML bytes. No FB, legacy X or publishing worker code was switched.
- Relevant local tests: 36 passed. Staged actual composite runtime tests:
  42 passed in 0.450 seconds. This included existing social-window and upcoming
  selection coverage as well as paid joins and portrait independence.
- Scoped scheduler restoration returned `ok=true`, `restore_errors=[]`.
  The selector unit error journal since activation had no entries when checked.

Durable release evidence is under
`/mnt/data-disk/mobo-paid-metrics-20261203/release/x/`:
`manifest.json`, `tests.txt`, `native-before.json`, `native-apply-after.json`,
`schedulers-apply-after.json`, and `ledger-before.sqlite3` (601321472 bytes).

## Live native read-only preview

The existing disabled template `9000000000008` (`mobo自动发布`, version 3) was
previewed once through its native API with `expected_version=3`, covering all
79 configured accounts. It ran from `2026-12-03T17:17:54+08:00` to
`2026-12-03T17:21:56+08:00` (242.51 seconds).

Saved settings remained: social launch window 0, metric window 1 (complete
Beijing date `2026-12-02`), both Moboreels/MoboShort products, drama spend
descending then material spend descending, account language, 1–1199 second
material duration, 3-day cooldown and 30-day material window. The saved revenue
portrait setting was unchanged; paid-priority selection receipts recorded
`profile_applied=false`.

Result: 61 candidates, 18 `x_auto_account_not_publishable` skips, 5 unique
stories and 8 unique materials. All 61 story IDs matched the first paid-spend
story in the same-language live candidate query. All 61 selection receipts
used `paid_metric_priority` / `mobo-paid-effects-v1`.

| Language | Story ID | Story spend | Material ID | Material spend | Accounts |
| --- | --- | ---: | --- | ---: | ---: |
| en | 68663322 | 3211.12 | 8653008 | 2172.54 | 33 |
| ko | 132518436 | 197.64 | 7912032 | 25.46 | 1 |
| ko | 132518436 | 197.64 | 7912067 | 8.57 | 1 |
| de | 162414412 | 129.96 | 8276906 | 129.96 | 2 |
| ja | 132516419 | 117.21 | 7735876 | 24.77 | 1 |
| ja | 132516419 | 117.21 | 8039085 | 0.31 | 15 |
| ja | 132516419 | 117.21 | 7911933 | null | 1 |
| es | 162395375 | 110.48 | 8276923 | 59.11 | 7 |

Spend uses the source table's units. A missing matching row is null, not zero.
This is a yesterday-window result, not today's realtime spend or lifetime spend.

Each unique material group had a representative account checked read-only
against the existing reuse service. For the three fallthrough groups:

- Account 48: material 7912032 (25.46) and 7751318 (23.08) returned `history`;
  chosen 7912067 (8.57) was not blocked.
- Account 78: material 7735876 (24.77) returned `history`; chosen 8039085 (0.31)
  was not blocked.
- Account 20: material 7735876 (24.77) and 8039085 (0.31) returned `history`,
  as did the preceding null-spend ID tie-break candidates. Chosen 7911933
  was not blocked and retained unknown spend. It cannot be described as a
  measured-spend winner; the saved template has no positive-spend minimum.

All eight chosen materials were directly verified against the current visible
same-institution project-2 social catalog and active data-source-6 material
rows. Their social shelf dates span September–November, consistent with launch
window 0. No product catalog launch date was used.

Preview config hash remained
`8b9b7e40f7ac54acb9b65d049409aca4b315c61591d35f760d713e8fc763c0a7`.
For this template, `x_auto_run`, `x_auto_task`, and `x_auto_material_ledger`
counts were all zero before and after; `reserved=false`. The preview evaluates
each account independently without reservations, so repeated candidates are
not frozen future tasks. Real execution still rechecks eligibility and reuse.

## Rollback

On CPU, after checking for intervening releases:

```sh
python3 /mnt/data-disk/mobo-paid-metrics-20261203/source/scripts/deploy_mobo_paid_metrics.py rollback --folder /mnt/data-disk/mobo-paid-metrics-20261203/release/x
```

Restore the recorded code pointer only. Keep the current ledger, receipts,
tokens and reservations; do not restore the old business ledger backup.
