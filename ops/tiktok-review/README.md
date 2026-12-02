# TikTok review workspace

Independent service for reviewing Yingliang AI Backend's Accounts API integration.
Public URL: `https://ai.yingliangads.com/tiktok-review/`.
Reviewer sign-in: `/tiktok-review/login`; private reviewer credentials are generated
on the server and never committed. Public company/product information, review guide,
privacy notice and terms require no login. The public guide embeds the English-captioned
recording at `/tiktok-review/demo.mp4` (2 minutes 50 seconds), captured from the live review
portal on 2026-12-02. The recording uses synthetic data and contains no reviewer password.

## Isolation

- No production application import, database, token, material or queue access.
- Independent OS user, encrypted grant storage, SQLite database, login and session cookie.
- systemd masks `/mnt/data-disk` and `/var/lib`, exposing only the review state directory;
  `/root`, `/home` and the production public docroot are inaccessible to this service.
- All account and demo receipt queries are session-scoped. Review cookies are not
  accepted by the production backend, whose cookie is `drama_admin_session`.
- Exact HTTP routes, same-origin JSON writes, CSRF tokens, one-time expiring OAuth state,
  failed-login throttling, encrypted tokens and response DTOs without credentials.
- Demo publication accepts only the included sample and a synthetic account. It creates
  local `demo_post_*` receipts. The official client has no publish endpoint and real
  accounts cannot use the demo post route. No schedules or background publishers exist.
- Session data is erased at logout, or within five minutes after the 12-hour expiry.
  Logout clears local grants; remote revocation is an explicit disconnect action.

## OAuth implementation status

The new app was rejected before an App ID or secret was issued. The deployed default
therefore leaves official OAuth unavailable and offers an explicitly labelled demo.
This is **not** a successful end-to-end TikTok API integration test.

Implemented: official authorization URL redirect, state/session binding, callback,
`/tt_user/oauth2/token/`, encrypted token persistence, `/business/get/` with basic fields,
`/business/video/settings/`, token refresh and remote revocation. Tests use a fake
TikTok transport. No existing production integration credentials are copied.

After app approval, set all three `TT_REVIEW_CLIENT_ID`, `TT_REVIEW_CLIENT_SECRET`, and
`TT_REVIEW_AUTHORIZATION_URL` in root-only `/etc/tiktok-review.env`. Obtain the URL from
**My Apps > App Detail > Basic Information > TikTok account holder authorization URL**;
do not invent client-key parameters. Register the exact trailing-slash callback:
`https://ai.yingliangads.com/tt-oauth/callback/`.
The service appends a random state and `disable_auto_auth=1` to the official URL.
Only restart `tiktok-review.service` after those three values are configured.
Actual review users may authorize only accounts they control; this portal never sends
real posts, including after OAuth is enabled.

## Validation and deployment

Run `python ops/tiktok-review/test_review.py`, `node --check ops/tiktok-review/static/app.js`
and `git diff --check`. Security tests cover session separation, CSRF/origin, callback
replay, permission refusal, encrypted grants, route boundaries and demo idempotency.

Commit and push the exact source first. CPU host fetches that GitHub commit and exports
only `ops/tiktok-review` to `/opt/tiktok-review/releases/<full-commit>`. Run
`python3 /opt/tiktok-review/releases/<full-commit>/deploy/install.py`.
The installer preserves previous configuration under `/mnt/data-disk/tiktok-review/backups/`,
installs the independent systemd unit and exact Nginx routes, and reloads only Nginx.
Production main/TT service PIDs are recorded before and after.

The initial credentials are stored at
`/mnt/data-disk/tiktok-review/private/reviewer-access.json` (root-only). Deliver them
privately, not in the public guide or a public Git commit. The included original sample
video has no soundtrack, customer media or production account information.

## Rollback

For the initial install: `systemctl disable --now tiktok-review.service`; remove only
`/etc/nginx/default.d/tiktok-review.conf`; `nginx -t && systemctl reload nginx`.
Keep `/mnt/data-disk/tiktok-review/state` and backups. Do not touch production databases,
tokens, queues or services. For subsequent versions, switch `/opt/tiktok-review/current`
to the recorded previous release, restore the review-specific unit/Nginx backup only
when changed, and restart only `tiktok-review.service`. Preserve current encrypted grants
and the encryption key; never roll back state to resurrect a revoked grant.

## Official references checked 2026-12-02

- [Authorization](https://business-api.tiktok.com/portal/docs/accounts-api-authorization/v1.3)
- [Authentication](https://business-api.tiktok.com/portal/docs/accounts-api-authentication/v1.3)
- [Basic profile](https://business-api.tiktok.com/portal/docs?id=1762228399168514)
- [Publishing settings](https://business-api.tiktok.com/portal/docs?id=1816387951979521)
- [Video publishing](https://business-api.tiktok.com/portal/docs?id=1762228496095234)
- [Publishing status](https://business-api.tiktok.com/portal/docs?id=1816387106635778)
