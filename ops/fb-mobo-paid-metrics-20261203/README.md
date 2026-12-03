# FB Mobo paid-effects selection

FB Mobo automatic templates formerly rejected paid-spend/ROAS thresholds and
populated candidate metrics with null. This release joins current visible,
same-institution social catalog stories to `ads_custom_source_insight` using
`data_source_id=story_id`, and material `resource_id=ads_custom_source.id`.
Only selected MoboReels/MoboShort products, platform, data_source 6 and
source_type 3 in complete Beijing metric dates contribute. Drama totals include
all paid rows of a story, independently of current material duration eligibility.
EXISTS membership prevents duplicate library rows from inflating spend.

Both drama and material spend/ROAS ranges apply before the configured two-stage
sort. Missing rows remain null; measured zero is zero; a query failure stays an
error. Existing social shelf-time windows, current visibility, media metadata,
Page authorization, language, captions, cooldown, unknown outcomes and material
reservations retain their checks.

For ordinary pure-Mobo templates with a paid primary drama order, each run
assigns an original material ID to at most one Page. Page, video and provider
edition language must agree. The planner uses the social catalog's audience
and theme labels with the serving Page revenue portraits. It matches positive
audience/theme pairs first and ranks eligible dramas and materials by their
configured metrics within each portrait preference. Remaining Pages use the
existing portrait fallback and the remaining eligible videos. An exhausted
pool has a distinct skip reason. Each run continuation reads its existing
assignments under the same SQLite transaction as the new tasks. Receipts
carry the portrait evidence, paid totals, dates and allocation policy
`fb-mobo-profile-paid-unique-v2`.

`scripts/preview_fb_mobo_paid.py` runs the live repository, Page guards and
the same run allocator against a read-only ledger. It checks uniqueness and
reads back run, task and publication counts and template configuration.

Deployment uses `scripts/deploy_fb_mobo_paid_metrics.py stage|apply --folder
/mnt/data-disk/fb-mobo-paid-metrics-20261203/release/fb-v3`. The earlier indexed
catalog release is retained in `release/fb-v2`. The installer verifies exact source
and live baseline hashes, stages only affected modules over the actual composite
runtime, tests it, takes an online ledger backup, and uses the existing graceful
FB owner switch plus scoped scheduler restoration. Static HTML is unchanged.

Rollback on CPU 43.166.187.96, after checking for intervening releases:

```sh
python3 /mnt/data-disk/fb-mobo-paid-metrics-20261203/source/scripts/deploy_fb_mobo_paid_metrics.py rollback --folder /mnt/data-disk/fb-mobo-paid-metrics-20261203/release/fb-v3
```

Keep current ledgers, receipts, tokens and reservations. Restore code only;
never restore the pre-deployment business ledger over newer publication facts.

An unrestricted catalog scan formerly forced the global source primary index.
A bounded production probe estimated 3,554,602 source rows and timed out at
8.431 seconds. Using the existing source/type/story index, the same read-only
query instead joined from the institution-scoped social catalog and returned
821 Arabic materials in 4.546 seconds. The date/product metric
query is independent; neither spend filters nor SQL time limits are relaxed.
