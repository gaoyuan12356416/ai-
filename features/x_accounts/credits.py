"""Read the running production App's billing balance without token mutation."""
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation
import json
import secrets
import urllib.error
import urllib.request


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def fetch_balance(token):
    request = urllib.request.Request('https://api.x.com/2/usage/credits', headers={
        'Authorization': 'Bearer ' + token, 'User-Agent': 'yingliang-x-account-list/1.0'})
    with urllib.request.build_opener(NoRedirect()).open(request, timeout=20) as response:
        raw = response.read(65537)
    if len(raw) > 65536:
        raise ValueError('balance response too large')
    payload = json.loads(raw, parse_float=Decimal)
    if not isinstance(payload, dict) or payload.get('errors') or not isinstance(payload.get('data'), dict):
        raise ValueError('balance unavailable')
    result = {}
    for key in ('total_balance', 'prepaid_balance', 'free_balance'):
        raw = payload['data'].get(key)
        if raw is None or isinstance(raw, bool):
            raise ValueError('invalid balance')
        try:
            number = Decimal(str(raw))
        except InvalidOperation:
            raise ValueError('invalid balance') from None
        if not number.is_finite() or (key != 'prepaid_balance' and number < 0):
            raise ValueError('invalid balance')
        result[key] = str(number)
    expected = max(Decimal('0'), Decimal(result['prepaid_balance']) + Decimal(result['free_balance']))
    if abs(Decimal(result['total_balance']) - expected) > Decimal('0.000001'):
        raise ValueError('inconsistent balance')
    return result


def fetch_current_credits(billing_token, app_name):
    result = {"app_name": app_name, "currency": "USD", "status": "unavailable",
              "source": "https://api.x.com/2/usage/credits"}
    if not billing_token:
        result["message"] = "当前 API 未配置余额查询凭据"
        return result
    try:
        balance = fetch_balance(billing_token)
    except Exception:
        # Neither an upstream body nor credentials belong in a browser DTO.
        result["message"] = "余额查询失败，请重试；当前余额未知"
        return result
    result.update(balance, status="live", checked_at_utc=datetime.now(timezone.utc).isoformat())
    return result


def fetch_owner_credits(runtime):
    """Use current-App grants; only the OAuth owner refreshes expired tokens."""
    fingerprint = runtime.current_app_fingerprint()
    result = {"app_name": runtime.OAUTH_APP_NAME, "currency": "USD",
              "status": "unavailable", "source": "https://api.x.com/2/usage/credits",
              "app_fingerprint": fingerprint,
              "message": "余额查询失败，请重试；当前余额未知"}
    actor = {"role": "admin", "user_id": "x-api-credit-reader",
             "tenant_key": "system", "name": "X balance reader"}
    with runtime._DB_LOCK:
        conn = runtime.db_connect()
        try:
            rows = [dict(row) for row in conn.execute(
                "SELECT id,x_user_id,access_expires_at FROM x_authorized_account "
                "WHERE status='active' AND publish_approved=1 AND deleted_at='' "
                "ORDER BY access_expires_at DESC,id DESC")]
        finally:
            conn.close()
    attempts = 0
    for row in rows:
        try:
            with runtime.account_lock("x:" + row["x_user_id"]):
                token = runtime.read_token_file(row["x_user_id"])
                if not secrets.compare_digest(str(token.get("oauth_client_id_sha256", "")), fingerprint):
                    continue
                if not token.get("access_token") or runtime.parse_iso_epoch(row["access_expires_at"]) <= runtime.now_epoch() + 120:
                    if attempts:
                        continue
                    attempts += 1
                    runtime.verify_account(row["id"], actor, "all", only_refresh_required=True,
                                           preserve_transient_status=True, require_publish_approved=True)
                    token = runtime.read_token_file(row["x_user_id"])
                else:
                    attempts += 1
                if not secrets.compare_digest(str(token.get("oauth_client_id_sha256", "")), fingerprint):
                    continue
                balance = fetch_balance(token["access_token"])
            result.update(balance, status="live", token_source="production_account",
                          checked_at_utc=datetime.now(timezone.utc).isoformat())
            result.pop("message", None)
            return result
        except urllib.error.HTTPError as exc:
            if exc.code not in (401, 403):
                return result
        except runtime.ServiceError:
            pass
        except Exception:
            return result  # Never expose upstream bodies or token material.
        if attempts >= 3:
            break
    # An opaque billing bearer may survive an App switch in the env file.
    billing = runtime.os.environ.get("X_BILLING_BEARER_TOKEN", "")
    billing_app = runtime.os.environ.get("X_BILLING_CLIENT_ID_SHA256", "")
    if billing and secrets.compare_digest(billing_app, fingerprint):
        result.update(fetch_current_credits(billing, runtime.OAUTH_APP_NAME))
        if result["status"] == "live":
            result["token_source"] = "production_app_billing"
            result.pop("message", None)
    return result
