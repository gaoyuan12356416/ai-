"""Read current publishing restrictions for a Business grant checked by the accounts service."""

import hmac
import json
import os
from . import channels


def check(handler):
    secret = os.environ.get("TT_ACCOUNTS_PUBLISHER_TOKEN", "")
    if not secret or not hmac.compare_digest(handler.headers.get("Authorization", ""), "Bearer " + secret):
        raise channels.ChannelError(403, "内部身份无效")
    size = int(handler.headers.get("Content-Length", 0))
    if not 0 < size <= 2048:
        raise channels.ChannelError(400, "账号参数无效")
    binding = json.loads(handler.rfile.read(size))
    facts = channels.public_accounts()
    if facts.get("account_source_available") is False:
        raise channels.ChannelError(503, "暂时无法校验频道限制")
    channel = binding["channel_id"]
    if binding["native_channel"]:
        facts = channels.with_backend_accounts(facts, {channel: dict(binding, backend_authorized=True)})
    row = next(
        (r for r in facts["items"] if str(r.get("source_account_id") or r.get("account_id")) == channel), {}
    )
    return {
        "allowed": row.get("is_active") == 1
        and row.get("account_status") == 2
        and not row.get("disable_publish")
        and not row.get("is_deleted")
    }
