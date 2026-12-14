"""Tenant-local channel list changes. The upstream directory and OAuth stay read-only."""
import json
from typing import NamedTuple

from .templates import WorkflowError


SCHEMA = """
CREATE TABLE IF NOT EXISTS youtube_channel_removal(
 tenant TEXT NOT NULL, channel_id TEXT NOT NULL, removed INTEGER NOT NULL,
 version INTEGER NOT NULL, updated_by TEXT NOT NULL, updated_at TEXT NOT NULL,
 PRIMARY KEY(tenant,channel_id));
"""


class State(NamedTuple):
    removed: bool = False
    version: int = 0


def removal_states(c, tenant):
    return {ch: State(bool(removed), version) for ch, removed, version in c.execute(
        'SELECT channel_id,removed,version FROM youtube_channel_removal WHERE tenant=?', (tenant,))}


def require_listed(c, tenant, channel_id):
    if c.execute("""SELECT 1 FROM youtube_channel_removal
                    WHERE tenant=? AND channel_id=? AND removed=1""", (tenant, channel_id)).fetchone():
        raise WorkflowError('channel_unavailable', '频道已从列表删除，请刷新后重新选择', 409)


def change(workflow, actor, payload, *, remove):
    from .channel_pool import iso, utc, release_claims
    from .global_pool import settings

    tenant, owner = workflow._actor(actor)
    items = payload.get('channels')
    if not isinstance(items, list) or not items:
        raise WorkflowError('invalid_channel', '请先选择频道')
    requested = {}
    for item in items:
        if (not isinstance(item, dict) or not isinstance(item.get('id'), str)
                or not isinstance(item.get('channel_id'), str) or not item['channel_id']
                or type(item.get('version')) is not int or item['version'] < 0):
            raise WorkflowError('invalid_channel', '频道信息不完整，请刷新后重试')
        requested[item['channel_id']] = (item['id'], item['version'])

    if workflow.channel_directory:
        identities = workflow.channel_directory.identities({local for local, _ in requested.values()})
    else:
        identities = {str(r['id']): r['channel_id'] for r in workflow.channels(actor)}

    changed, skipped = [], []
    stamp = iso(utc())
    with workflow.db(True) as c:
        states = removal_states(c, tenant)
        for ch, (local, version) in requested.items():
            current = states.get(ch, State())
            # A stale tab must never delete a restored channel or a reassigned local ID.
            if identities.get(local) != ch or version != current.version or current.removed == remove:
                skipped.append(ch)
                continue
            c.execute("""INSERT INTO youtube_channel_removal(tenant,channel_id,removed,version,updated_by,updated_at)
                         VALUES(?,?,?,?,?,?) ON CONFLICT(tenant,channel_id) DO UPDATE SET
                         removed=excluded.removed,version=excluded.version,
                         updated_by=excluded.updated_by,updated_at=excluded.updated_at""",
                      (tenant, ch, int(remove), version+1, owner, stamp))
            changed.append(ch)
            if remove:
                c.execute("""UPDATE youtube_channel_pool SET enabled=0,version=version+1,updated_by=?,checked_at=?
                             WHERE tenant=? AND channel_id=?""", (owner, stamp, tenant, ch))
                release_claims(c, tenant, shared=False, channel_id=ch)
                release_claims(c, tenant, shared=True, channel_id=ch)

        cfg = settings(c, tenant)
        before = cfg['version']
        if remove and changed:
            removed = set(changed)
            remaining = [ch for ch in cfg['channels'] if ch not in removed]
            if remaining != cfg['channels']:
                c.execute("""UPDATE youtube_global_pool SET channels=?,enabled=?,version=version+1,updated_by=?
                             WHERE tenant=?""", (json.dumps(remaining), int(cfg['enabled'] and bool(remaining)), owner, tenant))
                cfg = settings(c, tenant)
    return dict(changed=changed, skipped=skipped, previous_pool_version=before, pool=cfg)
