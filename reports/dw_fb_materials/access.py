"""Only active Feishu cookie identities with a live group 114 binding."""
from contextlib import closing
import hashlib
from http.cookies import SimpleCookie, CookieError
import re
import sqlite3
import time

import requests

from source import APP, env_values, mysql

GROUP_QUERY = """SELECT DISTINCT SHA2(LOWER(TRIM(g.email)),256)
FROM admin_role_user_groups x
JOIN admin_user_group g ON g.user_id=x.user_group_id AND g.status=0
JOIN admin_role_users u ON u.role_app_id=x.role_id AND u.user_id=g.sub_user_id
JOIN admin_role_apps a ON a.id=u.role_app_id AND a.role_id=u.role_id
WHERE x.role_id=114 AND TRIM(g.email)<>''"""


def group_members():
    hashes = set(mysql(GROUP_QUERY,auth=True,ms=3500).decode().splitlines())
    if any(not re.fullmatch('[a-f0-9]{64}', x) for x in hashes):
        raise RuntimeError('invalid membership response')
    return hashes


def allowed_tenants():
    # No forwarded headers, browser tokens or cookies on this request.
    r = requests.get('http://127.0.0.1:8787/api/auth/status',allow_redirects=False,timeout=(1,4))
    conf = r.json()
    if r.status_code!=200 or conf.get('enabled') is not True:
        raise RuntimeError('sign-in unavailable')
    values = conf.get('allowed_tenant_keys')
    if not isinstance(values,list) or not values:
        raise RuntimeError('no tenant configured')
    return frozenset(v for v in values if v)


def identity(con, token, now):
    row = con.execute("""SELECT s.tenant_key, s.source, s.expires_at, u.tenant_key, u.status, lower(trim(u.email)),
         (SELECT COUNT(*) FROM drama_admin_user x
          WHERE x.status='active' AND lower(trim(x.email))=lower(trim(u.email))) n, s.user_id
         FROM drama_admin_session s LEFT JOIN drama_admin_user u ON s.user_id=u.user_id
         WHERE s.session_token=? LIMIT 1""",(token,)).fetchone()
    if not row or int(row[2] or 0)<=now:
        return 401, None
    tenant,source,_,actual,state,email,n,uid = row
    if (not tenant or actual!=tenant or source not in ('feishu_internal','feishu_web')
            or state!='active' or not email or n!=1):
        return 403,None
    return 200,(tenant, hashlib.sha256(email.encode()).hexdigest(), str(uid))


def authorize(cookie, dbpath=APP/'data/drama_material_jobs.sqlite3', *,
              membership=group_members, tenants=allowed_tenants, cookie_name=None, actor=None):
    if not cookie or len(cookie)>16384:
        return 401
    try:
        name = cookie_name or env_values().get('DRAMA_SESSION_COOKIE_NAME','drama_admin_session')
        parsed = SimpleCookie()
        parsed.load(cookie)
        token = parsed[name].value if name in parsed else ''
        if not token or len(token)>512:
            return 401
        with closing(sqlite3.connect('file:'+str(dbpath)+'?mode=ro',uri=True,timeout=2)) as con:
            check, person = identity(con,token,int(time.time()))
            if check!=200:
                return check
            tenant,digest,uid = person
            if tenant not in tenants() or digest not in membership():
                return 403
            # A revocation while queued at the SQL gate must win.
            if identity(con,token,int(time.time())) != (200,person):
                return 403
            if actor is not None:
                actor.update(tenant_key=tenant, user_id=uid)
        return 200
    except CookieError:
        return 401
    except Exception:
        return 503


def active_actor(actor, membership, dbpath=APP/'data/drama_material_jobs.sqlite3', tenants=allowed_tenants):
    """Recheck a task owner supplied only by the trusted publishing service."""
    if not actor.get('user_id') or actor.get('tenant_key') not in tenants():
        return False
    sql = """SELECT lower(trim(u.email)) FROM drama_admin_user u
             WHERE u.user_id=? AND u.tenant_key=? AND u.status='active'
             AND (SELECT count(*) FROM drama_admin_user x WHERE x.status='active'
                  AND lower(trim(x.email))=lower(trim(u.email)))=1"""
    with closing(sqlite3.connect('file:'+str(dbpath)+'?mode=ro',uri=True,timeout=2)) as con:
        def find():
            return con.execute(sql,(actor['user_id'],actor['tenant_key'])).fetchall()
        rows = find()
        return bool(len(rows)==1 and rows[0][0] and hashlib.sha256(rows[0][0].encode()).hexdigest()
                    in membership() and rows==find())
