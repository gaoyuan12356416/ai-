# FB Mobo production acceptance — 2026-12-03

## Current allocation release, 19:06 Beijing

FB code `b9571be3c998d2023428e9686072a6c9ac8ac885` is active on
`43.166.187.96` at `/mnt/data-disk/fb-mobo-paid-metrics-20261203/release/fb-v3/candidate`.
The native service and its FB scheduler dependencies passed activation checks.
All 55 FB/catalog tests passed on the staged composite runtime. Profile access
was verified under the FB service account using the versioned MySQL portrait reader.

The read-only template 12 v3 preview at 19:06:49–19:07:57 Beijing covered 406 Pages.
It assigned 25 unique original IDs and 25 distinct source URLs across 11 localized
stories. English used 24 materials on 24 Pages and German used one on one Page.
All 25 selections matched positive audience and theme evidence, including five
that used a positive alternative to the Page's first preference. The snapshot
contained 27 materials, including two Japanese edits whose drama was on cooldown.
233 Pages exhausted eligible unassigned material, 138 had no eligible asset in
their language, four were on same-drama cooldown and six had no eligible Page
authorization. Independent replica reads matched all 25 story and material
spends for November 26–December 2, durations, product, visibility and language.
The template stayed disabled. Its run, task and publication counts stayed at zero.
Raw preview and deployment receipts are in `release/fb-v3`.

To revert only this allocation release, check for a subsequent deployment then run
the command on the CPU host. The prior runtime is `release/fb-v2/candidate`.
Keep the current ledger, authorizations and receipts.

```sh
python3 /mnt/data-disk/fb-mobo-paid-metrics-20261203/source/scripts/deploy_fb_mobo_paid_metrics.py rollback --folder /mnt/data-disk/fb-mobo-paid-metrics-20261203/release/fb-v3
```

## Earlier spend integration and repeated-selection diagnosis

The earlier preview below exposed a distribution defect. Its per-Page top
choice allowed two originals to be recommended on 258 Pages. It was superseded
by the run-wide allocation above.

The initial support commit `0f417c3b716e447676fc459a10e7c5ada265efd2` passed
54 relevant local and actual-runtime tests and was deployed to CPU
`43.166.187.96`. The full read-only preview then exposed an existing unrestricted
catalog query forcing a global PRIMARY scan. A bounded live EXPLAIN/query probe
confirmed the timeout and the appropriate existing source/type/story index.

Final code commit: `a1ef99507ab3ffad769f86c933337fd4a7c4c4af`, pushed before
deployment. The index follow-up passed 20 relevant local tests and 20 tests
in the staged actual runtime (1.740 seconds). No filter or timeout was relaxed.

## Active release

- Source: `/mnt/data-disk/fb-mobo-paid-metrics-20261203/source`.
- Runtime: `/mnt/data-disk/fb-mobo-paid-metrics-20261203/release/fb-v2/candidate`.
- Service: `fb-auto-post-service.service`; activation PID `230720`.
- Manifest verification: `2026-12-03T10:32:02+00:00`
  (`2026-12-03 18:32:02 Asia/Shanghai`).
- Installed hashes matched; configuration and template flags were unchanged.
- Scoped FB scheduler restoration: `ok=true`, `restore_errors=[]`.
- Prior support runtime: `release/fb/candidate`; the earlier social-clock
  runtime is retained as that release's rollback point.
- Final ledger backup: `release/fb-v2/ledger-before.sqlite3`, 3211751424 bytes.
  Both releases retain their own manifest, backup, tests and scheduler evidence.

## Completed native read-only selection preview

The active runtime's candidate repository and native Page guards/cooldowns were
run without initializing a writable store or creating a run/reservation. The
preview models a manual selection at its timestamp; later video preparation,
upload and platform publishing were not performed.

Target: existing template `12`, `moboreels自动发布`, version 3, disabled,
Page pools 63/72. Settings remained metric window 7 complete Beijing days
(`2026-11-26`–`2026-12-02`), drama spend minimum 5000, material spend minimum
1000, unrestricted social shelf date, 300–6000-second original videos,
48-hour same-drama cooldown and 30-day material cooldown.

Preview ran `2026-12-03 18:33:12`–`18:34:30 Asia/Shanghai` (77.76 seconds).
All 406 current Pages were represented:

- 258 selected a candidate.
- 138 had no candidate satisfying the template in their language.
- 4 were excluded by existing same-drama cooldown.
- 6 lacked an eligible Page authorization record.

| Language | Story | Story spend | Material ID | Material spend | Pages |
| --- | --- | ---: | --- | ---: | ---: |
| en | The Playboy Married A Genius (68663322) | 20777.25 | 7657632 | 9758.48 | 254 |
| de | Rückkehr mit seinen Drillingen (162414412) | 5498.75 | 8276906 | 5498.75 | 4 |

All 258 selections passed independent date, spend-threshold and duration checks
and carried `paid_metric_priority`. Values use the effects table's spend units.
Repeated materials across Pages are nonreserving previews; real execution still
rechecks current guards and occupancy.

Template configuration/version/status were unchanged. This template's
`fb_auto_run`, `fb_auto_task` and `fb_auto_publish_ledger` counts all stayed
0 → 0. The durable raw result is `release/fb-v2/native-preview.json`.

## Rollback

After checking for subsequent releases, run both commands in order to undo the
complete support change; the first alone reverts only the index follow-up:

```sh
python3 /mnt/data-disk/fb-mobo-paid-metrics-20261203/source/scripts/deploy_fb_mobo_paid_metrics.py rollback --folder /mnt/data-disk/fb-mobo-paid-metrics-20261203/release/fb-v2
python3 /mnt/data-disk/fb-mobo-paid-metrics-20261203/source/scripts/deploy_fb_mobo_paid_metrics.py rollback --folder /mnt/data-disk/fb-mobo-paid-metrics-20261203/release/fb
```

Restore code only. Keep current business ledgers, tokens, receipts and
reservations; do not restore old database backups over subsequent facts.
