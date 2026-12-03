# X Mobo paid-effects ranking

The operator's X template `9000000000008` (v3, disabled) selects MoboReels and
MoboShort with launch window 0, drama spend descending, material spend
descending, and a one-day metric window. The old Mobo adapter substituted
`MetricTotals()` for both levels, so displayed spend ranking used zero values
and identity tie-breaks. A native read-only preview confirmed this defect.

The existing `kunlunads_dev.ads_custom_source_insight` contains both products'
paid effects. Read-only inspection of 2026-12-02 found only platform 0,
data_source 6, source_type 3 for these two products. These are custom-source
material identities: `data_source_id` joins provider `story_id`, and
`resource_id` joins `ads_custom_source.id`.

## Resulting behavior

- Start with the existing institution/project/visible social catalog and
  template's language, products and launch window. The prior social shelf-time
  fix remains intact; product catalog times are never read here.
- Load only the selected Mobo products, platform and complete Beijing metric
  dates from the effects table. The template's one-day window still means
  yesterday; this change does not alter a saved filter or invent realtime data.
- A scoped `EXISTS` join enforces current social catalog membership without
  duplicating spend when provider rows repeat. The product/date index and an
  8-second query limit bound the read. No new cache, table, cron or writer exists.
- Sum paid rows across selected products for each story, then each canonical
  material ID. Drama totals include the whole story's source-material spend,
  not just materials still eligible for a particular account.
- Missing matching rows are `null` metrics and sort after measured values;
  measured zero remains zero. Query failures are errors, not empty/zero metrics.
  In mixed-product requests, a Mobo read error skips Mobo while a healthy sibling
  catalog can continue; no-candidate results retain the source error.
- The Mobo and DramaWave namespaces retain separate totals even if numeric
  story/material IDs collide.
- For ordinary Mobo-only templates whose primary drama order is spend or ROAS,
  preserve that paid order. Income portraits cannot override it or delay it.
  The selection receipt records `mobo-paid-effects-v1` and `profile_applied=false`.
  Explicit hit-drama matching and mixed-product portrait behavior are preserved.
- Existing account/language/media, time windows, cooldowns, reuse checks,
  reservations, links and frozen publication facts remain authoritative.

This release targets **X Tag automatic templates**. The legacy X and FB runtime
copies are not changed. It does not repair the separate historical portrait
mapping mismatch; paid-priority selection does not need that portrait lookup.

## Verification and deployment

Focused tests use a real in-memory SQL join to verify product/date/platform,
institution/visibility/source-type boundaries, duplicate membership, aggregation,
missing-vs-zero and namespace collision. Selector tests verify two-stage paid
ranking, material fallthrough, read failures and portrait independence. Existing
selector, social-window and upcoming-wait tests run against the staged actual
composite runtime before switching.

Use the exact pushed source checkout on CPU 43.166.187.96:

```sh
python3 scripts/deploy_mobo_paid_metrics.py stage --folder /mnt/data-disk/mobo-paid-metrics-20261203/release/x
python3 scripts/deploy_mobo_paid_metrics.py apply --folder /mnt/data-disk/mobo-paid-metrics-20261203/release/x
```

The installer verifies baseline hashes, overlays only four affected Python
modules, tests the real runtime, saves an online ledger backup and a manifest,
and uses the existing graceful X selector switch. It snapshots/restores scoped
X schedulers and checks template flags/configuration. It does not restart X
publishers, enable a template, create test posts or replay historical tasks.

Rollback on the CPU server:

```sh
python3 /mnt/data-disk/mobo-paid-metrics-20261203/source/scripts/deploy_mobo_paid_metrics.py rollback --folder /mnt/data-disk/mobo-paid-metrics-20261203/release/x
```

Keep the current ledger, receipts, tokens and reservations during rollback;
restore only the recorded code pointer. Reconcile intervening releases first.
