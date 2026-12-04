---
name: meta-violation-material-cleanup
description: Maintain the hourly Meta violation-material cover replacement and one-attempt old Creative cleanup for DramaWave, HotDrama, FreeReels and TopShort on CPU 43.166.187.96, including durable queues, shared object locks, and Feishu summaries to the configured authorized recipient. Do not use the disabled legacy Ad deletion workflow for this contract.
---

# Meta violation-material cover replacement

For the December 4 deletion race and 25-minute discovery failure, read
[deleted binding and scan leases](../../../../doc/20261204.meta-cover-deleted-bind-scan-lease.md).
After full Creative/binding/business-field verification, an Ad whose three
status fields are explicitly DELETED finishes obsolete without cleanup or
write replay. GET-only reconciliation can settle the original unknown receipt
and release only its verified reservations. Other payload drift remains
protected. Reverse discovery uses complete per-partition FIFO snapshots;
never wrap all historical ranges in a single lease. After reverse lookup,
validate at most 19,000 Ad IDs per read-only snapshot;
Runner still splits lineage reads at 1,900 IDs and each SQL page remains at
2,000 rows. Source mappings and credential routes share that snapshot and
are not cached between groups. Keep the 55-minute scan limit and all SQL
gate limits unchanged. A failed group leaves the entire batch unsealed,
so earlier discoveries cannot execute. Progress records checked/total IDs.
Failed partitions abort discovery, and current identity is revalidated before enqueue and execution.

For the December 2 Creative-name pause and slow workload reporter, read
[name recovery and reporter health](../../../../doc/20261202.meta-cover-name-repair.md).
Meta may regenerate trailing date/hash suffixes on an otherwise identical
nonempty user label. Preserve the exact base label and all business fields.
An unrecognized name-only mismatch before Ad binding remains unknown for that
resource and its dependents; other Ads continue. Verify all non-name fields
before classifying it as name-only, including during GET-only reconciliation.
Actual payload drift retains the existing halt. No CREATE or binding replay.
Four-hour workload cards show current worker/pause health even if the pause
began outside the reporting window; they do not add historical workload totals.
Create the additive reporting indexes during a backed-up, cover-only idle
maintenance window, not while a live writer is being drained. Keep frozen
reports, delivery receipts and the four-hour schedule unchanged.

As of 2026-11-18, the operator requires each four-hour report to contain only
the preceding completed four-hour workload. Set both report hours and lookback
hours to 4. Omit cumulative backlog/history and historical queue latency; count
Ad review waits processed within the interval by last outcome per object. For
Creative cleanup, count actual deletion/verification outcome events only.
This supersedes the rolling-24-hour reporting rules below. Preserve past frozen
reports and receipts. See [report deployment](../../../../doc/20261118.meta-cover-four-hour-workload.md)
for the reporter-only release override that preserves active worker/scanner PIDs.

## Current contract (2026-10-28)

The approved cover replacement plan supersedes the old five-plus-paused deletion contract. Preserve old code, task history, credentials, receipts and unknown fences, but keep meta-violation-material-cleanup.timer disabled. Do not run the old live run.py deletion entry point for this workflow.

Source: GitHub gaoyuan12356416/ai-, server-monitors/meta-violation-material-cleanup. Runtime: /mnt/data-disk/meta-violation-material-cleanup. current points to an exact GitHub release under releases/<sha>. Read [requirements](../../../../doc/20261028.meta-cover-replace/requirements.md), [API](../../../../doc/20261028.meta-cover-replace/api-doc.md) and [deployment](../../../../doc/20261028.meta-cover-replace/deploy.md). Older OPERATIONS.md/deployment-v3.md describe historical operations, not authorization to reactivate deletion.

## Selection and transformation

- Roots 1479 (DramaWave), 3302 (HotDrama), 979 (FreeReels), 3049 (TopShort) and their direct product children only, per the 2026-11-27 scope expansion. Similar names without a configured parent do not establish product membership. FreeReels/TopShort allow their own and DramaWave materials: the live first cohort's 6/8 materials all reused DramaWave, and each had an exact destination-product/content/language cover. Always use the Ad's root-product cover; never fall back to another product's cover. Existing HotDrama reuse is unchanged.
- Exact seven policies: Adult Nudity and Sexual Activity; Adult Sexual Solicitation and Sexually Explicit Language; Adult Sexual Exploitation; Human Exploitation; Violence & Graphic Content; Spam; Drugs and Pharmaceuticals.
- Scan the preceding three-day half-open window each hour. At least three distinct violating Ad IDs per attributable canonical material trigger; duplicate policies on one Ad count once.
- Include current already-qualified materials on the first scan. Persist triggers and waiting tasks beyond the rolling window. Each hour discover newly associated Ads; exclude queued/terminal pairs and proven historical Ad deletion receipts before expensive reads.
- Replace only nondeleted Ads currently free of review issues. Review/appeal waits are durable and checked hourly. Current source identity, account, credentials and Meta binding must agree before writes.
- Fetch ads_drama_resource.cover by root product, drama and language. Use object_story_spec.link_data.picture directly; never download/upload an image as an intermediate step.
- Source type must be drama (data_source=6). Preserve existing HotDrama reuse of DramaWave materials; always resolve the cover using the Ad's root product, exact shared content ID and language.
- Preserve observed creative_sourcing_spec.destination_screenshot_spec OPT_OUT and page-equal object_id; unsupported media sourcing or a different object_id remains a per-Ad failure.
- The creation wire projection omits read-only enable_direct_install=False and Meta's retired standard_enhancements aggregate only when individual feature settings exist. Keep the full expected payload/hash and strict readback; preserve every individual setting except the explicit 2026-10-28 approved absence of video_auto_crop after conversion to an image. Keep submitting its original value; accept only its absence on a verified single-image Creative, never a changed value or missing other feature. Do not reset prior failures to test a new release.
- Preserve the full destination including query parameters, copy, CTA, deep links, attribution and identity fields. Unsupported meaningful parameters, ambiguous covers or multi-drama conversions fail explicitly; do not invent defaults or drop fields.
- Readback may accept only the observed exact administrative Creative name suffix (original name plus date and 32 lowercase hex digits), never a changed ad headline. For Meta-generated video/image Auto Creative labels only, recognize the full generated media/date/hash plus optional date/hash suffix pattern as administrative metadata. Both requested and returned labels must match that pattern; do not require the generated media/date/hash itself to identify the business payload, which is verified separately. User-defined labels, Ad name and displayed headline remain strict. Permit missing retired standard_enhancements only when creation_payload validated its omission; preserve all individual features and verify any returned aggregate.
- Binding readback may normalize only the three derived post tracking actions using verified old/new Creative effective_object_story_id with the same Page. During Meta propagation, derived post rows may reference either the verified old or verified new post ID on the same Page, never an unrelated ID. Compare the entire tracking multiset including duplicates; Pixel, conversion IDs, extra fields and action counts remain exact. Unknown bindings require fresh Ad and Creative GET plus full payload verification before confirming; never resend the binding.
- effective_object_story_id can be absent until binding. Refresh the new Creative after the accepted binding and verify its payload before comparing derived post tracking. A still-unavailable post identity is unknown awaiting GET-only reconciliation, not permission to replay a binding.
- Meta can temporarily omit only the three derived post tracking rows just after binding. If the full non-post tracking multiset and every other Ad field are unchanged and any returned post rows are verified old/new identities, retain unknown (no success/deletion admission) for GET-only reconciliation instead of halting unrelated Ads. Missing/changed Pixel, conversion, extra action, parent or bid still triggers the parameter-change halt.
- An accepted binding POST can be followed by a stale GET returning the exact original Creative. Retain this single task as unknown with its reservation, without halting unrelated Ads, resending the POST or admitting cleanup. Fresh Ad/Creative GETs and full existing verification must confirm it. A genuinely changed business parameter still triggers the existing halt.
- Reuse only matching account/full payload/cover version. Without reliable cover version, scope reuse to the batch.

## Write and deletion boundary

Create/reuse a cover Creative, verify it, update only the original Ad's creative field, and read back the binding and unchanged parameters. Only confirmed successful replacement queues the old Creative; success and cleanup admission commit atomically. A created Creative with failed binding does not authorize old Creative deletion.

Deduplicate cleanup by account and old Creative. Finish related replacements, check known references hourly, then merge complete account inventories covering all nondeleted Ads including archived. Reference inventories request 500 rows per page to reduce HTTP overhead; follow every returned pagination cursor, preserve identity/status/duplicate/page-completeness checks, and never treat a partial or failed inventory as absence of references. Any remaining reference, unreadable page, unknown outcome or unresolved appeal blocks deletion. Never expand Ad modification scope solely to clear references.

Hold shared object reservations through final reference verification and deletion. Commit the shared and local once-delete intent before sending. This workflow sends at most one DELETE per old Creative across Ads/batches/restarts. Historical success receipts are reusable; unknown fences take precedence. An unrelated old definite failure does not consume this newly approved post-replacement attempt.

Definite failure is not automatically retried. Unknown writes are reconciled read-only; missing objects or permission errors do not prove deletion. A known-ID unknown creation may be accepted after exact ID/account and payload verification, allowing only the first unsent Ad binding; never replay CREATE. Deletion failure does not undo a successful cover replacement.

## Concurrency and storage

For the repeated 2026-11-27 scan statement timeout (MySQL 3024), see
[scan recovery and product expansion](../../../../doc/20261127.meta-cover-scan-products.md).
Page source aliases before filtering sparse empty original-source values, then
hydrate matched primary keys in the same snapshot. Keep 64 aliases per scalar
lookup, the 120-second statement limit and complete CSV/JSON/whitespace scans.
A statement timeout may restart the whole failed scan once with fresh evidence;
never splice a broken snapshot or reset terminal/unknown tasks. The reporter
has its own release drop-in; update and back it up as well as the worker link.

For a transient read-only SQL timeout/disconnect, see
[source retry recovery](../../../../doc/20261118.meta-cover-source-retry.md).
The affected lane retries a fresh snapshot with 30-to-300-second backoff;
submitted tasks drain and retain receipts. Permanent source-integrity failures
and concurrent write/ledger halts still create a durable pause. Do not clear
unknown fences, reset terminal tasks, or replay writes to recover a source outage.

For the 2026-11-13 `OperationalError` pause and report/worker lock contention,
read [database recovery](../../../../doc/20261116.meta-cover-sqlite-recovery.md).
The cover queue uses WAL so consistent report snapshots can overlap worker
commits. Preserve FULL synchronization and current receipts. Database copies
use SQLite backup rather than copying only the main file while WAL is active.
Composite `ads_source` discovery uses the covering `(source_type,source_id)`
index in exhaustive bounded ranges, including tied source values and historical
CSV/JSON/whitespace encodings. Preserve the existing statement limit and FIFO.

For account usage collapsing global concurrency or scan SQL disconnects, read
[account throttling and scan reuse](../../../../doc/20261103.meta-cover-throughput-scan/README.md).
Cover execution scopes an exact-account BUC header to that account: usage at
70% lowers its two-slot ceiling to one, below 60% restores it, and 85% retains
the existing cooldown. App/unknown-scope pressure and explicit rate limits stay
global; the 32-slot and 24-starts/second ceilings remain. Cooling accounts are
skipped before SQL preparation. A request encountering account cooldown yields
the cover task instead of holding the entire cycle: unsent writes defer, sent
writes retain receipts for GET-only reconciliation without replay. Scan evidence uses a
bounded read-only snapshot; reverse lookup uses one per complete partition.
A transient connection error may restart the entire
failed scan once in a new batch, never splice partial pages or retry media writes.

For a backlog concentrated in few accounts, consume the existing source buffer
before SQL top-ups unless a ready account without buffered context can use a
free execution slot. Global free slots alone do not justify another snapshot
when account budgets are full. Keep source TTL and per-account limits unchanged.

Worker and temporary acceptance units use KillSignal=SIGINT, KillMode=mixed and
TimeoutStopSec=180. Signal the coordinator first so it drains mysql subprocesses;
the default control-group SIGINT can produce mysql exit 130 and a false SQL
failure pause. The timeout still kills remaining processes as a group. A pause
may only be archived after its exact cause and current receipts are verified.

Use 32 Ad execution workers. All GET/POST/DELETE in both lanes share one Graph governor: initial/max in-flight 32, per-account 2, total request starts 24/second; respect platform cooldowns and reduce later concurrency. The governor gradually recovers (+2 per 20 seconds with fresh pressure below 60) after throttling. The Ad lane fills free execution slots without waiting for an entire wave. The caller prepares at most 64 contexts per short SQL snapshot, bounded by current free slots plus one execution-capacity buffer; retained prefetched work is at most one capacity after submission. Keep two executing tasks per account, bounded ahead-of-time preparation, and the 30-second freshness check before every write. Freshness starts before SQL preparation, not when SQL returns. Expired unsubmitted contexts are re-read at most once per cycle, then safely deferred; no write is replayed. Use read-only FIFO Gate with SQL_GATE_BYPASS=0 and verified @@read_only=1. Never bypass through direct drivers or mysql.real.

The existing meta-cover-worker.service owns two independent loops in one process: Ad replacement and old-Creative cleanup. Cleanup defaults to four workers (cover_cleanup_workers, range 1..4), consumes its durable queue independently, and never runs at the end of each Ad cycle. Both loops share the same governor and legacy lease, so they do not double request limits or deadlock on two exclusive legacy locks. Skip local cleanup candidates while related replacement tasks remain pending/in-progress/review/unknown, except provably unstarted rows in failed scans; this scheduling filter does not replace complete Meta inventory, object reservations, fresh checks or one-attempt deletion. Existing historical reference waits retain their next-check times.

Recover inflight tasks/reservations only once before starting either loop. Every hour drain both loops before GET-only reconciliation; shutdown and legacy-priority handoff also drain both before releasing the lease. Empty cleanup polling reads only SQLite. A real execution failure takes precedence over a simultaneous normal handoff. Performance records include lane and execution interval; reports use the union of active intervals, never the sum of overlapping lane durations.

Continue immediately while queued work makes progress, back off two seconds on all-deferred waves, and idle for 30 seconds only with no ready Ads. LegacyPriorityWindow is a cooperative handoff: drain, release the shared lock, wait until the old job's priority window ends, then reacquire. Unexpected process failures use systemd Restart=on-failure; durable write pauses return status 78 and RestartPreventExitStatus=78 keeps them stopped. Never clear a pause or unknown fence as part of automatic restart. Per-cycle phase/HTTP/wait metrics are persisted under runtime/performance/YYYYMMDD.jsonl without payloads or credentials; write failures in this auxiliary telemetry are logged, not a business halt.

cover.sqlite3 is separate from /mnt/data-disk/fb-ad-asset-delete/tasks.sqlite3. Preserve both. New shared reservations/once guards are additive and visible to existing deletion claim_object. Do not fabricate old jobs or import their backlog. Only an exclusive worker process lock plus proof the previous worker exited permits recovery. Sent intents become unknown; provably unsent work may be prepared again. Never clear unknown fences to force replay.

## Commands and units

For a `worker_or_ledger_error` pause caused by
`InterruptedError('stop_requested')`, read
[cooperative interruption recovery](../../../../doc/20261103.meta-cover-interrupt/README.md).
CoverGraph normalizes only an active cooperative read stop to RequestNotSent:
unsent tasks defer, sent writes retain unknown outcomes for GET-only
reconciliation, and cleanup requires a new complete reference check. Never
clear arbitrary pauses or reset all failed/unknown tasks to recover this case.

From this release's module directory, use cover.py --config <runtime>/config.json with:
- preview --max-ads 256: isolated preview ledger and read-only Graph.
- scan: source discovery and durable queue only.
- work --once --max-ads 256: one bounded Ad cycle and one independent cleanup cycle; newly queued cleanup may be consumed by the subsequent continuous run.
- work: continuous worker; requires cover_live_enabled=true.
- status: read counters without recovering tasks.
- notify: send one frozen rolling-24-hour summary at the latest four-hour Beijing reporting boundary; `--dry-run` previews without sending. Missing report settings retain the historical daily behavior.

New units: meta-cover-scan.service/.timer, meta-cover-worker.service, meta-cover-notify.service/.timer. Scan timer runs every hour. Do not assume a unit is enabled from its file; verify systemctl state. cover-write-paused.json is durable stop evidence for unexpected parameter changes or write risks; investigate before resuming.

As of 2026-10-29, Feishu summaries to 郜远 run once daily at 09:30 Asia/Shanghai and cover the preceding 24-hour half-open window. Disable batch-completion sends from both scanner and worker. Count actual outcome events once per object inside the window, including older tasks completed today, rather than summing batch totals. Label live backlog/review/unknown counts with their snapshot timestamp. Include average/P95/sample count for available ledger stages; queue/reference waits are not pure API execution times and overlapping rows cannot be added. Freeze body/data under cover-daily-YYYYMMDD and reuse the existing end notice phase/UUID/receipt; sending/unknown notices are not replayed. Preserve old batch notices for audit. The timer has no boot/minute/catch-up trigger.

## Deployment and rollback

Use deploy/install_cover.py prepare/apply/rollback from the exact GitHub release. For subsequent cover-only code fixes, prepare --active-ledgers-only may preserve the unmodified legacy ledger in place only after proving its switch false and its service/timer inactive and disabled; it still takes fresh consistent backups of both cover ledgers and the shared deletion ledger, config and units. Existing full historical backups remain untouched. Test locally, commit/push, fetch exact SHA, back up code/config/units/ledgers, and verify before activation. Keep the old deletion timer off. First live cohort is at most 256 naturally matching Ads; validate actual throughput/rate limits, parameter readbacks, deletion receipts and Feishu before continuing.

For the 2026-10-29 report-only release, use the existing prepare backup followed by deploy/install_cover_report.py apply/rollback. This switches only the code link and notification units; it preserves execution config and does not restart the API or resume a stopped worker. Require idle scanner/worker before switching so no loaded old code can send batch notices. See doc/20261029.meta-cover-daily-report/README.md.

For the 2026-10-29 independent-lane repair, use deploy/install_cover_worker.py prepare <release>, then apply <backup> (no --active-ledgers-only flag). This narrow scope always backs up the cover queue, cover audit and shared task SQLite through consistent online backups, plus config and units. Require idle cover scanner/worker/notifier and disabled legacy cleanup, exact current/candidate cover Store hash equality, and AST equality of the API cover-reservation/once-delete/transaction/claim contract and its selected helpers. Unrelated API list/recheck methods and unrelated active deletion jobs do not block this code-only switch: neither API code nor shared schema is modified. The generic installer and its original active-job gates remain unchanged. Recheck compatibility before apply/rollback; preserve the latest ledgers and all receipts on rollback. Use the matching worker installer for rollback. Validate a bounded natural backlog cohort with work --once, then enable/start the existing continuous worker. Preserve the daily 09:30 notifier and old deletion timer state. Compare throughput using identical round-time denominators and report task execution timings separately from historical queue age. See doc/20261029.meta-cover-throughput/README.md.

Stop new admissions and drain in-flight operations on rollback. Restore code/config/units while keeping current ledgers and additive shared guards so unknown fences remain effective. Never overwrite progress with an old SQLite backup. Deleted Creative IDs cannot be restored by switching old code or rebinding the old ID. Deployment and real-write claims require current server receipts; local tests alone do not establish completion.

## Source/reference optimization and four-hour reporting (2026-10-29)

The user authorized another measured optimization, deployment and report routing change. Source preparation reuses one short FIFO read-only snapshot per wave instead of opening three separate sessions; no lifetime cache or SQL gate bypass. Reference pagination increases from 100 to 500 only after read-only complete-inventory comparisons; all account/status/archived/completeness and delete freshness/write-once rules remain. Compare old/new with identical read-only source and account samples, then validate bounded natural live tasks and full-cycle throughput; report sample-size and workload differences.

The requested recipient is Feishu chat oc_b633b6fba2c78f43ef1ebacd314d518c. The new report schedule is every four hours at Beijing 01:30/05:30/09:30/13:30/17:30/21:30, each summarizing the preceding 24-hour half-open window, preserving the user's original near-day summary requirement. Set cover_report_hours=4 and cover_report_lookback_hours=24 separately. This supersedes the once-daily schedule above. Preserve historical daily/batch notices and unknown-send fences. Use a dedicated recipient config; do not edit the shared old private-recipient credential file. Freeze window/body/destination and deduplicate that window and destination. Deployment may send the latest completed reporting boundary once to verify actual delivery, then the timer owns subsequent reporting boundaries.
