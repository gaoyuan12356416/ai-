# TikTok review workspace

Independent service for reviewing Yingliang AI Backend's Accounts API integration.
Public URL: `https://ai.yingliangads.com/tiktok-review/`.
Reviewer sign-in: `/tiktok-review/login`; private reviewer credentials are generated
on the server and never committed. Public company/product information, review guide,
privacy notice and terms require no login. The public guide embeds the English-captioned
recording at `/tiktok-review/demo.mp4` (2 minutes 50 seconds), captured from the live review
portal on 2026-12-02. The recording uses synthetic data and contains no reviewer password.

## Isolation

### Current authorization-only phase (2026-12-07)

User direction: provide an authorization page like the X account page; the user will
arrange account holders to authorize before further publishing tests. The shareable
entry is **https://ai.yingliangads.com/tiktok-review/accounts**, without an invitation
or backend password. The former `/test#invite=...` entry displays the same page.

- Mirrors the X page's connect/list/verify workflow, with permission and lifecycle
  columns. It exposes no composer, video preview, publishing action or publication API
  capability. Public sessions and former invitations receive `account_authorizer`.
- Each session can access only accounts it has connected. The TikTok callback, not
  possession of the page URL or a browser-supplied identity, establishes account ownership.
- New `retained_accounts` metadata keeps authorized grants in encrypted `accounts`
  storage after browser logout/expiry. Reauthorization of the same TikTok account
  reuses the account ID, updates the grant and binds its page access to the new session.
- Ordinary reviewer demo and temporary grants retain their original cleanup behavior.
- Disconnect deletes retained credentials only after TikTok confirms revocation.
- Startup preserves any previous test grants and converts old `integration_tester`
  sessions to authorization-only. Publisher methods remain as tested internal code;
  no public login route now issues a publishing-capable session. Do not re-enable a
  publishing role until the user returns with the designated authorized test account.

The earlier private publishing-test design below is historical implementation context,
superseded by this authorization-only phase for all public entry points.

- No production application import, database, token, material or queue access.
- Independent OS user, encrypted grant storage, SQLite database, login and session cookie.
- systemd masks `/mnt/data-disk` and `/var/lib`, exposing only the review state directory;
  `/root`, `/home` and the production public docroot are inaccessible to this service.
- All account and demo receipt queries are session-scoped. Review cookies are not
  accepted by the production backend, whose cookie is `drama_admin_session`.
- Exact HTTP routes, same-origin JSON writes, CSRF tokens, one-time expiring OAuth state,
  failed-login throttling, encrypted tokens and response DTOs without credentials.
- Demo publication accepts only the included sample and a synthetic account, creating
  local `demo_post_*` receipts. Ordinary reviewer credentials cannot call real publishing.
- Private `/tiktok-review/test#invite=...` invitations establish separate integration
  test sessions. Invitation secrets are exchanged for HttpOnly sessions, removed from
  the address bar, and never stored in Git or the public guide. The invitation expires
  after 14 days; sessions last 12 hours. No schedules or background publishers exist.
- Real publishing requires a live account in that session, `video.publish`, current
  account settings, verified sample URL, a `[TEST]` caption, content rights, target-account
  acknowledgment and explicit final public-post consent. Only `review-sample-v1` is allowed.
- Durable `live_posts` receipts are committed before the outbound request. Duplicate
  operations and the same account/sample are reused while pending, ambiguous, or complete.
  Only confirmed failure/rejection permits a new submission. Restart/timeout never resends.
- Real receipts survive logout/expiry without retaining tokens. Reauthorizing the same
  account through a test session restores its receipts; unrelated accounts cannot see them.
- Session data is erased at logout, or within five minutes after the 12-hour expiry.
  Logout clears local grants; remote revocation is an explicit disconnect action.

## OAuth implementation status

The app `7715372359020085266` was confirmed approved on 2026-12-07. Checked permission
leaves: Get account user basic info and Video publish. Approval and passing mock tests
are **not** evidence of a successful real account authorization or publication; the
designated account holder must complete those through the private test link.

Implemented: official authorization URL redirect, state/session binding, callback,
`/tt_user/oauth2/token/`, encrypted token persistence, `/business/get/` with basic fields,
`/business/video/settings/`, token refresh and remote revocation. Tests use a fake
TikTok transport. No existing production integration credentials are copied.

Configure all three `TT_REVIEW_CLIENT_ID`, `TT_REVIEW_CLIENT_SECRET`, and
`TT_REVIEW_AUTHORIZATION_URL` in root-only `/etc/tiktok-review.env`. The approved app's
account-holder authorization URL was checked in My Apps. The registered callback has
**no trailing slash**: `https://ai.yingliangads.com/tt-oauth/callback`.
Set `TT_REVIEW_REDIRECT_URI` to that exact value; both route forms remain handled.
The service appends a random state and `disable_auto_auth=1` to the official URL.
Only restart `tiktok-review.service` after those three values are configured.
Actual users may authorize only accounts they control. An invitation alone does not
authorize any TikTok account and never triggers a post.

Run `deploy/configure_integration.py --credentials-file <root-only-json>` from the
exact GitHub release to configure the issued new-app credentials and generate a private
invitation. It backs up the review env first and preserves the encryption key.
After deploying the route, run `deploy/verify_sample_url.py` to add a URL-prefix property,
serve its signature from isolated state, and verify **only** `/tiktok-review/`.
The verified receipt is `/mnt/data-disk/tiktok-review/state/url-property.json`.
Private invitation delivery: `/mnt/data-disk/tiktok-review/private/integration-access.json`.

Publishing calls `/business/video/publish/` with the fixed original sample and preserves
`share_id` plus `request_id`. Read-only polling calls `/business/publish/status/`.
Only `PUBLISH_COMPLETE` confirms publication; `post_ids` can arrive later. No receipt or
ambiguous transport outcome is treated as success. Operator reconciliation must preserve
unknown rows; do not clear them or blindly retry. Revocation removes local grants only
after TikTok confirms, and never deletes a post or receipt.

## Validation and deployment

Run `python -m unittest discover -s ops/tiktok-review -p 'test_*.py'`, `node --check ops/tiktok-review/static/app.js`
and `node --check ops/tiktok-review/static/integration.js`,
and `git diff --check`. Security tests cover session separation, CSRF/origin, callback
replay, permission refusal, encrypted grants, route boundaries and demo idempotency.

Commit and push the exact source first. CPU host fetches that GitHub commit and exports
only `ops/tiktok-review` to `/opt/tiktok-review/releases/<full-commit>`. Run
`python3 /opt/tiktok-review/releases/<full-commit>/deploy/install.py`.
The installer preserves previous configuration under `/mnt/data-disk/tiktok-review/backups/`,
installs the independent service, restarts only `tiktok-review.service`, and reloads
Nginx only if its review route configuration changed. The current SQLite state is backed
up consistently, but deployment and rollback never replace current receipts or grants.
Production main/TT service PIDs are recorded before and after.

The initial credentials are stored at
`/mnt/data-disk/tiktok-review/private/reviewer-access.json` (root-only). Deliver them
privately, not in the public guide or a public Git commit. The included original sample
video has no soundtrack, customer media or production account information.

## Rollback

**Authorization retention compatibility:** the earlier releases delete account grants
when browser sessions expire. After this phase receives a real grant, do not switch
back to an unmodified earlier server: carry forward the `retained_accounts` cleanup,
logout and role restrictions. Preserve the current database and encryption key. A
page-only rollback may restore static files without changing server code; do not
re-expose the previous composer. For a full rollback before any real authorization,
verify that the account and real-post counts are zero, then restore the exact previous
release. Never restore a database snapshot over current grants or publishing receipts.

For the initial install: `systemctl disable --now tiktok-review.service`; remove only
`/etc/nginx/default.d/tiktok-review.conf`; `nginx -t && systemctl reload nginx`.
Keep `/mnt/data-disk/tiktok-review/state` and backups. Do not touch production databases,
tokens, queues or services. For subsequent versions, switch `/opt/tiktok-review/current`
to the recorded previous release, restore the review-specific unit/Nginx backup only
when changed, and restart only `tiktok-review.service`. Preserve current encrypted grants
and the encryption key; never roll back state to resurrect a revoked grant.
When rolling back to the earlier demo-only release, clear only the three `TT_REVIEW_*`
OAuth credentials/URL in the active env, retaining its encryption key, invitation and
all current state. That earlier version assumes the slash callback and cannot start
with this new app's no-slash authorization URL. Retain the issued credentials privately
for reactivation. The original session table schema remains compatible with that release.

## Official references checked 2026-12-07

- [Authorization](https://business-api.tiktok.com/portal/docs/accounts-api-authorization/v1.3)
- [Authentication](https://business-api.tiktok.com/portal/docs/accounts-api-authentication/v1.3)
- [Basic profile](https://business-api.tiktok.com/portal/docs?id=1762228399168514)
- [Publishing settings](https://business-api.tiktok.com/portal/docs?id=1816387951979521)
- [Video publishing](https://business-api.tiktok.com/portal/docs?id=1762228496095234)
- [Publishing status](https://business-api.tiktok.com/portal/docs?id=1816387106635778)
- [URL ownership verification](https://business-api.tiktok.com/portal/docs?id=1769324038780930)
