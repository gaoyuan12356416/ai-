"""Offline only. Verify the original upstream receipt before piping a JSON record on stdin."""
import json
import sqlite3
import sys

from .provider import ProviderError, normalize_link, normalize_receipt
from .service import Problem, identity
from .store import Store


def reconcile(path, record):
    tenant, user, request = record["tenantKey"], record["userId"], record["requestId"]
    if not isinstance(tenant, str) or type(user) not in (int, str):
        raise ValueError("缺少用户信息")
    owner = identity({"tenant_key": tenant, "user_id": user})
    store = Store(path, existing=True)
    original = store.get_link(owner, request)
    if not original or original["requestId"] != request or original["state"] != "unknown":
        raise ValueError("原请求不存在或不需要核对")
    payload = normalize_link(original)
    if "payload" in record and normalize_link(record["payload"]) != payload:
        raise ValueError("原请求与核对参数不符")
    result = normalize_receipt(record["result"])
    return store.resolve_link(owner, request, result, evidence=record["evidence"])["state"]


def main():
    # Avoid logging operator input, link targets, owner data or reconciliation evidence.
    try:
        if len(sys.argv) != 2:
            raise ValueError
        state = reconcile(sys.argv[1], json.load(sys.stdin))
    except (OSError, ValueError, KeyError, TypeError, sqlite3.Error, ProviderError, Problem):
        print('{"state":"not_applied"}')
        return 1
    print(json.dumps({"state": state}))
    return 0


if __name__ == "__main__":
    sys.exit(main())
