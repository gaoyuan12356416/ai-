# X application switching and authorization status

Changing the OAuth Client ID does not transfer user grants or their billing
account. Tokens now record a Client ID SHA256 at authorization and refresh.
When the current application differs, the account projects `reauth_required`
and neither verification, refresh nor publishing can use its old token.
Deployment enables strict handling of legacy unbound tokens after tagging them
with the previously running Client ID. Existing disabled accounts stay disabled.

Both account pages show the current API name and distinguish 已授权 from
待重新授权. The personal page supplies a login action; the global list can filter
pending accounts. Under the operator's 2026-10-29 rule, any user allowed to
open the authorization page may complete X OAuth. The account belongs to the
backend user who completes authorization, even if previously owned by someone
else. The same X user updates the same row, retaining its ID, language, publish
approval, configured schedules and all publication history. Ownership changes
are audited atomically; see `doc/x-reauth-ownership/README.md`.

The production balance monitor reads the running service's application and
checks its configured Client ID hash. Its optional app-only billing bearer
supports checking credits while all user accounts await authorization.
The CPU timer checks the shared balance each hour. Each check reads
`threshold_usd` from `/mnt/data-disk/x-api-credit-monitor/config.json`.
Lisa API uses USD 300. Each hour with a confirmed total below USD 300
triggers one reminder in the configured Feishu group with the existing
open-ID mention. Readings of USD 300 or more stop reminders immediately.

The monitor persists the attempt before sending. A rerun in the same
clock hour cannot duplicate a delivered or uncertain reminder, even after
a temporary recovery. Failed reads remain unknown. A fresh low reading in
a later hour gets a new UUID. Prior uncertain deliveries remain available
in `unresolved_hourly_alerts` for reconciliation and are never replayed.
Deploy both monitor scripts together. For a monitor-only change, switch
the monitor's `current` link and retain config, state, transport and timer.

## Deployment

`scripts/deploy_x_app_switch.py --config /private/config.json` performs a
read-only preflight. Add `--apply` only for the explicitly authorized application
switch. Run from a clean, GitHub-fetched checkout. Private configuration contains:

- The server credential JSON path; old and new Client ID SHA256 values.
- The user-facing `app_name` and exact live-file hash `baseline` mapping.
- `feishu_recipient` with receive_id_type=chat_id, receive_id, mention_open_id
  and recipient_name. Existing bot credentials are retained on the server.

The deployer copies the current live composite and overlays only the reviewed
account module, blocker helper and two HTML pages. It preserves the previously
deployed preflight-count and platform-sharing changes. The credit monitor is
staged separately with its server-only transport helper.

It pauses execution triggers, drains existing workers, holds the shared locks,
backs up databases/tokens/configuration, marks active old grants as pending,
clears obsolete OAuth states and switches the application configuration. It
does not modify any queue, Post ID, material binding, failed attempt or unknown
outcome. OAuth, its dependent Auto service and the main API are restarted; the
previous trigger/pool-scheduler states are restored only after readiness and
ledger-count checks. An unresolved cutover leaves publishers held with a private
manifest for inspection.

## Acceptance and rollback

Verify production Client ID fingerprint, billing balance, real account-list
status counts, public HTML and health endpoints. Have one operator authorize an
existing business account and confirm that its identity/owner/settings remain
unchanged; validate a single new publication via the normal ledger and X
readback before declaring production publishing healthy. Authorization/status
checks alone are not publication acceptance.

The private backup manifest names the prior runtime and monitor releases,
original environment, account database snapshot, token files and timer states.
Never restore database snapshots over current publishing facts. After any new
OAuth grant, never overwrite its token with an old backup. To return to the
previous App, retain the app-binding guard, drain workers, restore only the old
App configuration and rebind the credit monitor. Restore old account statuses
only for rows whose current credential remains bound to the previous App;
new-App credentials need another login. Code-only rollback must retain the
binding guard or fully reconcile credentials before enabling publishing.

## Validation

Focused tests cover cross-App read/refresh/publish rejection before network,
same-account reauthorization preserving IDs/ownership/language/approval, strict
legacy-token handling, disabled-account preservation, balance queries without
authorized users, hourly USD 300 boundary and deduplication, and real Feishu mention
payload/receipt. Existing OAuth and monitor regression suites also apply.
