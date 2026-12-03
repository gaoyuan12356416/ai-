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

For ordinary pure-Mobo templates with a paid primary drama order, profile
ranking and the former top-50 random choice cannot override that order. The
first available material in the highest available drama is selected; equal
drama metrics use a stable story ID tie-break, then material metric and ID.
Explicit hit-drama workflows and other products retain their prior selection
behavior. Selection receipts carry `fb-mobo-paid-effects-v1`, measured spend
and complete metric dates. No saved template settings are changed.

`scripts/preview_fb_mobo_paid.py` runs the live candidate repository and native
per-Page guards/cooldowns without constructing a writable store or creating
any run, task, link or reservation. It models a manual selection at the preview
time. It does not perform later video preparation or platform publishing. Run
and task counts, template version, configuration and status are read back.

Deployment uses `scripts/deploy_fb_mobo_paid_metrics.py stage|apply --folder
/mnt/data-disk/fb-mobo-paid-metrics-20261203/release/fb`. It verifies exact source
and live baseline hashes, stages only affected modules over the actual composite
runtime, tests it, takes an online ledger backup, and uses the existing graceful
FB owner switch plus scoped scheduler restoration. Static HTML is unchanged.

Rollback on CPU 43.166.187.96, after checking for intervening releases:

```sh
python3 /mnt/data-disk/fb-mobo-paid-metrics-20261203/source/scripts/deploy_fb_mobo_paid_metrics.py rollback --folder /mnt/data-disk/fb-mobo-paid-metrics-20261203/release/fb
```

Keep current ledgers, receipts, tokens and reservations. Restore code only;
never restore the pre-deployment business ledger over newer publication facts.
