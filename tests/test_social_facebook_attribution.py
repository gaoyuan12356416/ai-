"""Offline FB attribution, identity immutability and source safety tests."""
import copy
import hashlib
import json
import os
import sqlite3
import stat
import tempfile
import unittest
from contextlib import closing, contextmanager
from pathlib import Path
from unittest.mock import patch
from urllib.parse import urlencode

from features.social_analytics import facebook as fb


NOW = "2026-10-20T09:00:00Z"
LATER = "2026-10-20T09:01:00Z"
CREATED = "2026-10-19T01:00:00Z"
PUBLISHED = "2026-10-19T03:00:00Z"
NEW_ID = "a" * 32


@contextmanager
def database(path):
    with closing(sqlite3.connect(path)) as conn:
        with conn:
            yield conn


def write_table(conn, name, records, integers=()):
    columns = list(records[0])
    conn.execute("CREATE TABLE " + name + "(" + ",".join(
        column + (" INTEGER" if column in integers else " TEXT") for column in columns) + ")")
    conn.executemany("INSERT INTO " + name + " VALUES(" + ",".join("?" for _ in columns) + ")",
                     [tuple(row[column] for column in columns) for row in records])


def long_url(site, task_id, **overrides):
    query = dict(c=("yingliang_post_CLV_VL_999*1792371600noneen*English Drama*FBauto*1"
                    if site == "2049" else
                    "yingliang_post_CLV_VL_facebook_999*1792371600noneen*English Drama*none*1"),
                 af_adset="Frozen Page", af_adset_id="999", af_ad="Video_contentid[dramA]",
                 af_ad_id="55", af_channel="AIpost" if site == "2049" else "248",
                 af_c_id=task_id, af_dp="dramA")
    query.update(overrides)
    return "https://www.dramawavew2a.com/ads/" + ("0/2049" if site == "2049" else "101/2310") + "/view?" + urlencode(query)


class FacebookAttributionTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.source, self.users, self.ledger = [self.root / name for name in ("fb.sqlite3", "users.sqlite3", "ledger.sqlite3")]
        self.snapshot = dict(
            actor=dict(tenant_key="tenant-A", user_id="creator", user_name="郜远", business_owner_id="248", sub_user_id="248"),
            attribution=dict(task_id=NEW_ID, page_id="999", page_name="Frozen Page", material_id="55",
                             material_name="Video", content_id="dramA", language="en", drama_name="English Drama",
                             tag="none", sub_user_id="248"),
            page=dict(page_id="999", page_name="Frozen Page"),
            material=dict(material_id="55", material_name="Video", content_id="dramA",
                          language="en", drama_name="English Drama"))
        with database(self.users) as conn:
            write_table(conn, "drama_admin_user", [
                dict(user_id="creator", tenant_key="tenant-A", name="郜远"),
                dict(user_id="editor", tenant_key="tenant-A", name="编辑人"),
                dict(user_id="runner", tenant_key="tenant-A", name="执行人")])
        with database(self.source) as conn:
            write_table(conn, "fb_auto_task", [dict(id=1, run_id=10, template_id=3, template_version=7,
                page_id="999", material_id="55", content_id="dramA", status="published",
                long_url=long_url("2049", "1"), short_url="https://gy.g2flow.com/s2l/fb/1.html",
                graph_post_id="999_100", unknown_outcome=0, created_at_utc=CREATED,
                completed_at_utc=PUBLISHED)], ("id", "run_id", "template_id", "template_version", "unknown_outcome"))
            write_table(conn, "fb_auto_template", [dict(id=3, owner_user_id="248", created_by="creator",
                created_name="郜远", created_at_utc=CREATED)], ("id",))
            write_table(conn, "fb_auto_template_version", [
                dict(template_id=3, version=1, created_by="creator", created_at_utc=CREATED),
                dict(template_id=3, version=7, created_by="editor", created_at_utc=LATER)], ("template_id", "version"))
            write_table(conn, "fb_auto_run", [dict(id=10, template_id=3, template_version=7,
                                                  trigger_type="manual")], ("id", "template_id", "template_version"))
            write_table(conn, "fb_auto_publish_ledger", [dict(task_id=1, page_id="999", material_id="55",
                status="published", graph_post_id="999_100", unknown_outcome=0,
                updated_at_utc=PUBLISHED)], ("task_id", "unknown_outcome"))
            write_table(conn, "fb_video_task", [dict(task_id=NEW_ID, batch_id="batch", tenant_key="tenant-A",
                owner_user_id="creator", page_id="999", material_id="55", content_id="dramA", status="published",
                snapshot_json=json.dumps(self.snapshot), ledger_id=1, long_url=long_url("2310", NEW_ID),
                short_url="https://gy.g2flow.com/s2l/facebook/1.html", graph_post_id="999_101",
                unknown_outcome=0, created_at_utc=CREATED, updated_at_utc=PUBLISHED)], ("ledger_id", "unknown_outcome"))
            write_table(conn, "fb_video_link", [dict(id=1, task_id=NEW_ID, long_url=long_url("2310", NEW_ID),
                short_url="https://gy.g2flow.com/s2l/facebook/1.html", created_at_utc=CREATED)], ("id",))
            write_table(conn, "fb_video_batch", [dict(batch_id="batch", tenant_key="tenant-A",
                owner_user_id="creator", owner_name="郜远", operation_id="operation", created_at_utc=CREATED)])

    def tearDown(self):
        self.temp.cleanup()

    def run_collect(self, now=NOW, **kwargs):
        return fb.collect(self.source, self.users, self.ledger, now=now, **kwargs)

    def read(self, now=NOW):
        return fb.read_facebook(dict(SOCIAL_ANALYTICS_FACEBOOK_ATTRIBUTION_DB=self.ledger,
                                     SOCIAL_ANALYTICS_FACEBOOK_NOW=now))

    def change(self, sql, args=(), path=None):
        with database(path or self.source) as conn:
            conn.execute(sql, args)

    def saved(self, site="2049"):
        with database(self.ledger) as conn:
            conn.row_factory = sqlite3.Row
            return dict(conn.execute("SELECT * FROM social_facebook_identity WHERE site_id=?", (site,)).fetchone())

    def test_full_snapshot_attribution_uses_original_creator_and_manual_submitter(self):
        result = self.run_collect(mode="full")
        self.assertEqual(result["status"], "complete")
        catalog, errors, meta = self.read()
        self.assertFalse(errors)
        self.assertEqual({row["owner"] for row in catalog}, {"creator"})
        self.assertEqual({row["tenant"] for row in catalog}, {"tenant-A"})
        self.assertEqual({row["owner_label"] for row in catalog}, {"郜远"})
        self.assertEqual({row["sub_user_id"] for row in catalog}, {"248"})
        self.assertEqual({row["site_id"] for row in catalog}, {"2049", "2310"})
        self.assertEqual({row["link_type"] for row in catalog}, {"auto_template", "manual"})
        self.assertEqual({row["channel"] for row in catalog}, {"facebook:999"})
        self.assertEqual({row["drama_label"] for row in catalog}, {"English Drama"})
        self.assertTrue(all(row["publications"][0]["date"] == "2026-10-19" for row in catalog))
        self.assertTrue(all(value["freshness"] == "fresh" for value in meta.values()))

    def test_source_cursor_tracks_late_updates_rollbacks_and_parent_changes(self):
        from features.social_analytics.facebook_changes import install
        self.change("UPDATE fb_auto_task SET status='ready',graph_post_id=''")
        self.change("UPDATE fb_auto_publish_ledger SET status='ready',graph_post_id=''")
        with database(self.source) as conn:
            install(conn)
        self.assertEqual(self.run_collect()["sources"]["2049"]["scan"], "baseline")
        result = self.run_collect(LATER)["sources"]
        self.assertTrue(all(r["scan"] == "incremental" and r["inspected"] == 0 for r in result.values()))
        with database(self.source) as conn:
            conn.execute("UPDATE fb_auto_task SET long_url='rolled-back'")
            conn.rollback()
        self.assertEqual(self.run_collect(LATER)["sources"]["2049"]["inspected"], 0)
        self.change("UPDATE fb_auto_task SET status='published',graph_post_id='999_100' WHERE id=1")
        self.change("UPDATE fb_auto_publish_ledger SET status='published',graph_post_id='999_100'")
        with patch.object(fb, "_upsert_record", side_effect=ValueError("transaction failed")):
            with self.assertRaises(ValueError):
                self.run_collect(LATER)
        result = self.run_collect(LATER)
        self.assertEqual(result["sources"]["2049"]["inspected"], 1)
        self.assertEqual(len(json.loads(self.saved()["publications_json"])), 1)
        self.assertEqual(self.run_collect(LATER)["sources"]["2049"]["inspected"], 0)
        self.change("UPDATE fb_auto_template SET created_by='different'")
        self.assertEqual(self.run_collect(LATER)["sources"]["2049"]["conflicts"], 1)
        self.change("DELETE FROM fb_auto_task WHERE id=1")
        self.assertEqual(self.run_collect(LATER)["sources"]["2049"]["count"], 0)
        self.change("UPDATE fb_video_task SET graph_post_id='changed'")
        self.assertEqual(self.run_collect(LATER)["sources"]["2310"]["conflicts"], 1)
        with database(self.source) as conn:
            conn.execute("DROP TRIGGER social_fb_track_fb_auto_task_insert")
        self.assertEqual(self.run_collect(LATER)["sources"]["2049"]["scan"], "baseline")
        with database(self.source) as conn:
            install(conn)
        self.assertEqual(self.run_collect(LATER)["sources"]["2049"]["scan"], "baseline")

    def test_backlog_stays_stale_until_every_changed_key_is_committed(self):
        from features.social_analytics import facebook_changes as changes
        with database(self.source) as conn:
            changes.install(conn)
        self.run_collect()
        for key in (2,3,4):
            self.change("INSERT INTO fb_auto_task(id,status,long_url) VALUES(?,'skipped','')", (key,))
        with patch.object(changes, "TASKS_PER_RUN", 1):
            first = self.run_collect(LATER)["sources"]["2049"]
            self.assertEqual((first["status"],first["pending"]), ("stale",2))
            self.assertEqual(self.read(LATER)[2]["facebook:2049"]["freshness"], "stale")
            self.change("UPDATE fb_auto_publish_ledger SET graph_post_id='late' WHERE task_id=1")
            for _ in range(3):
                final = self.run_collect(LATER)["sources"]["2049"]
            self.assertEqual((final["status"],final["pending"],final["conflicts"]), ("partial",0,1))

    def test_replace_of_alternate_unique_key_registers_displaced_task(self):
        from features.social_analytics.facebook_changes import install
        with database(self.source) as conn:
            conn.execute("CREATE UNIQUE INDEX natural_task ON fb_auto_task(run_id,page_id)")
            install(conn)
        self.run_collect()
        self.change("INSERT OR REPLACE INTO fb_auto_task(id,run_id,page_id,status,long_url) VALUES(2,10,'999','skipped','')")
        site = self.run_collect(LATER)["sources"]["2049"]
        self.assertEqual((site["scan"],site["count"],site["conflicts"]), ("incremental",0,1))

    def test_legacy_scan_passes_old_capacity_and_keeps_late_receipt(self):
        self.change("UPDATE fb_auto_task SET status='ready',graph_post_id=''")
        self.change("UPDATE fb_auto_publish_ledger SET status='ready',graph_post_id=''")
        with database(self.source) as conn:
            conn.executemany("INSERT INTO fb_auto_task(id,status,long_url) VALUES(?,'skipped','')",
                             ((i,) for i in range(2, 250003)))
        self.assertEqual(self.run_collect()["sources"]["2049"]["count"], 1)
        self.change("UPDATE fb_auto_task SET status='published',graph_post_id='999_100' WHERE id=1")
        self.change("UPDATE fb_auto_publish_ledger SET status='published',graph_post_id='999_100'")
        self.assertEqual(self.run_collect(LATER)["sources"]["2049"]["changed"], 1)
        self.assertEqual(len(json.loads(self.saved()["publications_json"])), 1)
        self.assertEqual(self.run_collect(LATER)["sources"]["2049"]["changed"], 0)
        with fb.readonly(self.source) as conn:
            self.assertEqual(sum(1 for _ in fb.iter_rows(conn, "fb_auto_task", "id")), 250002)

    def make_netshort(self):
        saved = dict(provider="netshort", creator=dict(user_id="creator", tenant_key=""),
                     material=dict(material_id="55", content_id="dramA", resource_type_v2="netshort"),
                     link=dict(link_id="1234567890", page_id="999",
                               short_url="https://ai.yingliangads.com/n/ABCDefgh12345678",
                               target_url="https://dms.netshortpay.com/api/base/n/Key_12"))
        self.change("ALTER TABLE fb_auto_task ADD COLUMN moboreels_json TEXT DEFAULT '{}'")
        self.change("UPDATE fb_auto_task SET moboreels_json=?,long_url=?,short_url=?",
                    (json.dumps(saved), saved["link"]["target_url"], saved["link"]["short_url"]))
        return saved

    def test_netshort_rechecks_unresolved_receipt_and_preserves_owner_and_post(self):
        self.make_netshort()
        with patch.object(fb, "identity_netshort", side_effect=fb.AttributionError("source_identity_mismatch")):
            self.assertEqual(self.run_collect()["status"], "partial")
        before = self.saved()
        self.assertEqual(before["status"], "unresolved")
        self.assertNotEqual(before["publications_json"], "[]")
        self.assertEqual(self.run_collect(LATER)["status"], "complete")
        after = self.saved()
        item = json.loads(after["identity_json"])
        self.assertEqual((item["owner"], item["tenant"], item["product"]), ("creator", "tenant-A", "netshort"))
        self.assertTrue(item["excluded"])
        self.assertEqual(before["publications_json"], after["publications_json"])
        rows, errors, meta = self.read(LATER)
        self.assertFalse(errors)
        self.assertEqual([row["site_id"] for row in rows], ["2310"])
        self.assertEqual(meta["facebook:2049"]["outside_scope_count"], 1)
        self.change("UPDATE fb_auto_publish_ledger SET unknown_outcome=1")
        self.assertEqual(self.run_collect(LATER)["status"], "partial")
        self.assertEqual(self.saved()["publications_json"], after["publications_json"])

    def test_netshort_requires_frozen_product_creator_page_material_and_both_links(self):
        saved = self.make_netshort()
        for section, key, value in (("creator", "user_id", "editor"), ("creator", "tenant_key", "other"),
                                    ("material", "resource_type_v2", "moboreels"),
                                    ("material", "material_id", "other"), ("material", "content_id", "other"),
                                    ("link", "page_id", "other"), ("link", "link_id", ""),
                                    ("link", "short_url", "other"), ("link", "target_url", "other")):
            with self.subTest(key=key):
                changed = copy.deepcopy(saved)
                changed[section][key] = value
                self.change("UPDATE fb_auto_task SET moboreels_json=?", (json.dumps(changed),))
                self.assertEqual(self.run_collect()["status"], "partial")
                self.assertEqual(self.saved()["status"], "unresolved")
        saved["link"]["target_url"] += "?af_c_id=1"
        self.change("UPDATE fb_auto_task SET moboreels_json=?,long_url=?",
                    (json.dumps(saved), saved["link"]["target_url"]))
        self.assertEqual(self.run_collect()["status"], "partial")
        self.assertEqual(self.saved()["error_code"], "netshort_link_identity_invalid")

    def make_moboreels(self):
        saved = dict(creator=dict(user_id="creator", tenant_key="tenant-A"),
                     material=dict(material_id="55", content_id="dramA", resource_type_v2="moboreels"),
                     link=dict(short_link_id="s" * 64, short_url="https://example.test/m/short",
                               koc_code="KOC123", story_id="dramA", status="succeeded",
                               target_url="https://eng.moboreels.com/story/KOC123"))
        self.change("ALTER TABLE fb_auto_task ADD COLUMN moboreels_json TEXT DEFAULT '{}'")
        self.change("UPDATE fb_auto_task SET moboreels_json=?,long_url=?,short_url=?",
                    (json.dumps(saved), saved["link"]["target_url"], saved["link"]["short_url"]))
        return saved

    def test_moboreels_recovers_old_unresolved_rows_and_preserves_publications(self):
        self.make_moboreels()
        reader = fb._read_old
        def legacy_reader(conn):
            records = list(reader(conn))
            for record in records:
                record["evidence"].pop("moboreels", None)
            return records
        with patch.object(fb, "_read_old", side_effect=legacy_reader):
            self.run_collect()
        before = self.saved()
        self.assertEqual(before["status"], "unresolved")
        self.assertEqual(self.run_collect(LATER)["status"], "complete")
        after = self.saved()
        identity = json.loads(after["identity_json"])
        self.assertEqual(identity["owner"], "creator")
        self.assertEqual(identity["product"], "moboreels")
        self.assertEqual(identity["exclusion_reason"], "outside_dramawave_report_scope")
        self.assertEqual(after["status"], "frozen")
        self.assertEqual(after["publications_json"], before["publications_json"])
        self.assertNotEqual(after["publications_json"], "[]")
        catalog, errors, meta = self.read(LATER)
        self.assertFalse(errors)
        self.assertEqual([r["site_id"] for r in catalog], ["2310"])
        self.assertEqual(meta["facebook:2049"]["outside_scope_count"], 1)
        self.assertEqual(self.run_collect(LATER)["sources"]["2049"]["changed"], 0)

    def test_new_moboreels_does_not_change_frozen_dramawave_evidence(self):
        self.run_collect()
        before = self.saved()
        self.change("ALTER TABLE fb_auto_task ADD COLUMN moboreels_json TEXT DEFAULT '{}'")
        self.assertEqual(self.run_collect(LATER)["status"], "complete")
        for key in ("identity_json", "evidence_json", "evidence_hash", "publications_json", "frozen_at"):
            self.assertEqual(self.saved()[key], before[key])

    def test_moboreels_missing_proof_is_not_a_domain_based_exemption(self):
        self.change("UPDATE fb_auto_task SET long_url='https://eng.moboreels.com/story/KOC123'")
        self.assertEqual(self.run_collect()["status"], "partial")
        self.assertEqual(self.saved()["error_code"], "link_identity_invalid")

    def test_moboreels_mismatched_product_owner_material_or_link_stays_unresolved(self):
        saved = self.make_moboreels()
        for section, key, value in (("creator", "user_id", "editor"),
                                     ("material", "resource_type_v2", "dramawave"),
                                     ("material", "material_id", "other"),
                                     ("link", "story_id", "other"),
                                     ("link", "status", "pending"),
                                     ("link", "target_url", "https://evil.test/story/KOC123"),
                                     ("link", "koc_code", "other")):
            with self.subTest(section=section, key=key):
                changed = copy.deepcopy(saved)
                changed[section][key] = value
                self.change("UPDATE fb_auto_task SET moboreels_json=?", (json.dumps(changed),))
                self.assertEqual(self.run_collect()["status"], "partial")
                self.assertEqual(self.saved()["status"], "unresolved")

    def test_moboreels_bad_json_is_local_and_does_not_hide_other_source(self):
        self.make_moboreels()
        self.change("UPDATE fb_auto_task SET moboreels_json='broken'")
        result = self.run_collect()
        self.assertEqual(result["sources"]["2049"]["conflicts"], 1)
        self.assertEqual(result["sources"]["2310"]["status"], "complete")

    def test_moboreels_invalid_host_or_port_is_a_local_identity_error(self):
        saved = self.make_moboreels()
        for url in ("https://moboreels.com.evil.test/story/KOC123",
                    "https://eng.moboreels.com:bad/story/KOC123"):
            saved["link"]["target_url"] = url
            self.change("UPDATE fb_auto_task SET moboreels_json=?,long_url=?", (json.dumps(saved), url))
            self.assertEqual(self.run_collect()["status"], "partial")
            self.assertEqual(self.saved()["error_code"], "moboreels_link_identity_invalid")

    def test_moboreels_unconfirmed_publication_remains_a_conflict(self):
        self.make_moboreels()
        self.change("UPDATE fb_auto_publish_ledger SET unknown_outcome=1")
        self.assertEqual(self.run_collect()["status"], "partial")
        self.assertNotEqual(self.saved()["status"], "frozen")

    def test_moboreels_frozen_owner_and_publication_cannot_be_replaced(self):
        saved = self.make_moboreels()
        self.run_collect()
        before = self.saved()
        saved["creator"]["user_id"] = "editor"
        self.change("UPDATE fb_auto_task SET moboreels_json=?", (json.dumps(saved),))
        self.assertEqual(self.run_collect(LATER)["status"], "partial")
        after = self.saved()
        self.assertEqual(after["status"], "conflict")
        self.assertEqual(after["identity_json"], before["identity_json"])
        self.assertEqual(after["publications_json"], before["publications_json"])

    def manual_drama_label(self, raw, label):
        from datetime import datetime
        saved = copy.deepcopy(self.snapshot)
        saved["material"]["drama_name"] = raw
        saved["attribution"]["drama_name"] = label
        epoch = int(datetime.fromisoformat(CREATED.replace("Z", "+00:00")).timestamp())
        url = long_url("2310", NEW_ID, c=f"yingliang_post_CLV_VL_facebook_999*{epoch}noneen*{label}*none*1")
        self.change("UPDATE fb_video_task SET snapshot_json=?,long_url=?", (json.dumps(saved), url))
        self.change("UPDATE fb_video_link SET long_url=?", (url,))

    def make_manual_moboreels(self):
        saved = copy.deepcopy(self.snapshot)
        saved["material"]["source_product"] = "moboreels"
        saved["moboreels"] = dict(
            creator=dict(user_id="creator", tenant_key="tenant-A"),
            link=dict(short_link_id="m" * 64, short_url="https://example.test/m/manual",
                      koc_code="MAN123", story_id="dramA", status="succeeded",
                      target_url="https://eng.moboreels.com/story/MAN123"))
        link = saved["moboreels"]["link"]
        self.change("UPDATE fb_video_task SET snapshot_json=?,long_url=?,short_url=?",
                    (json.dumps(saved), link["target_url"], link["short_url"]))
        self.change("UPDATE fb_video_link SET long_url=?,short_url=?",
                    (link["target_url"], link["short_url"]))
        return saved

    def test_social_moboreel_exact_label_requires_matching_story(self):
        saved = self.make_manual_moboreels()
        for label, story in [('社媒moboreel-extra', 'dramA'), ('社媒moboreel', 'bad'), ('社媒moboreel', 'dramA')]:
            saved['material']['source_product'] = label
            saved['moboreels']['link']['story_id'] = story
            self.change('UPDATE fb_video_task SET snapshot_json=?', (json.dumps(saved),))
            self.run_collect()
            row = self.saved('2310')
            if label == '社媒moboreel' and story == 'dramA':
                self.assertEqual(row['status'], 'frozen')
                self.assertTrue(json.loads(row['identity_json'])['excluded'])
            else:
                self.assertEqual(row['status'], 'unresolved')

    def test_manual_moboreels_recovers_and_is_absent_from_dramawave_catalog(self):
        self.make_manual_moboreels()
        reader = fb._read_new

        def legacy_reader(conn):
            records = list(reader(conn))
            for record in records:
                record["evidence"].pop("moboreels", None)
            return records

        with patch.object(fb, "_read_new", side_effect=legacy_reader):
            self.run_collect()
        before, other = self.saved("2310"), self.saved("2049")
        self.assertEqual(before["error_code"], "link_identity_invalid")
        self.assertEqual(self.run_collect(LATER)["status"], "complete")
        after = self.saved("2310")
        identity = json.loads(after["identity_json"])
        self.assertEqual((identity["site_id"], identity["product"], identity["owner"]),
                         ("2310", "moboreels", "creator"))
        self.assertEqual(identity["exclusion_reason"], "outside_dramawave_report_scope")
        self.assertEqual(after["status"], "frozen")
        self.assertEqual(after["publications_json"], before["publications_json"])
        self.assertEqual(self.saved("2049"), other)
        catalog, errors, meta = self.read(LATER)
        self.assertFalse(errors)
        self.assertEqual([row["site_id"] for row in catalog], ["2049"])
        self.assertEqual(meta["facebook:2310"]["outside_scope_count"], 1)

    def test_queued_manual_moboreels_is_excluded_without_inventing_publication(self):
        self.make_manual_moboreels()
        self.change("UPDATE fb_video_task SET status='queued',graph_post_id=''")
        self.assertEqual(self.run_collect()["status"], "complete")
        self.assertEqual(self.saved("2310")["publications_json"], "[]")
        self.assertEqual([row["site_id"] for row in self.read()[0]], ["2049"])

    def test_manual_product_evidence_does_not_change_existing_dramawave_freeze(self):
        self.run_collect()
        before = self.saved("2310")
        saved = copy.deepcopy(self.snapshot)
        saved["material"]["source_product"] = "dramawave"
        saved["moboreels"] = {}
        self.change("UPDATE fb_video_task SET snapshot_json=?", (json.dumps(saved),))
        self.assertEqual(self.run_collect(LATER)["status"], "complete")
        self.assertEqual(self.saved("2310"), before)

    def test_manual_moboreels_requires_product_owner_and_successful_frozen_link(self):
        saved = self.make_manual_moboreels()
        changes = [
            (("material", "source_product"), "dramawave"),
            (("moboreels", "creator", "user_id"), "editor"),
            (("moboreels", "creator", "tenant_key"), "other-tenant"),
            (("moboreels", "link", "story_id"), "other-drama"),
            (("moboreels", "link", "status"), "pending"),
            (("moboreels", "link", "koc_code"), "OTHER"),
            (("moboreels", "link", "short_url"), "https://example.test/wrong"),
            (("moboreels",), {}),
        ]
        for keys, value in changes:
            with self.subTest(keys=keys):
                changed = copy.deepcopy(saved)
                target = changed
                for key in keys[:-1]:
                    target = target[key]
                target[keys[-1]] = value
                self.change("UPDATE fb_video_task SET snapshot_json=?", (json.dumps(changed),))
                self.assertEqual(self.run_collect()["status"], "partial")
                self.assertEqual(self.saved("2310")["status"], "unresolved")

    def test_manual_display_label_matches_publisher_normalization(self):
        for raw in ("", None, "A*B", "A" * 600):
            with self.subTest(raw=raw):
                label = str(raw or "none").replace("*", " ")[:512]
                self.manual_drama_label(raw, label)
                # Read before freezing to exercise the exact identity checker.
                with fb.readonly(self.source) as conn:
                    record = fb._read_new(conn)[0]
                owner = fb.identity_new(record, fb.users_snapshot(self.users))
                self.assertEqual(owner["owner"], "creator")
                self.assertEqual(owner["drama"], "dramA")

    def test_title_enrichment_before_first_collection_uses_frozen_url(self):
        self.manual_drama_label("Original title", "Unrelated title")
        self.run_collect()
        self.assertEqual(self.saved("2310")["status"], "frozen")
        row = next(r for r in self.read()[0] if r["site_id"] == "2310")
        self.assertEqual(row["drama_label"], "Unrelated title")
        self.assertEqual(row["owner"], "creator")

    def test_attribution_title_must_still_match_exact_url(self):
        changed = copy.deepcopy(self.snapshot)
        changed["attribution"]["drama_name"] = "Does not match frozen campaign"
        self.change("UPDATE fb_video_task SET snapshot_json=?", (json.dumps(changed),))
        self.run_collect()
        self.assertEqual(self.saved("2310")["status"], "unresolved")

    def test_material_title_refresh_preserves_frozen_attribution_and_receipt(self):
        self.manual_drama_label("", "none")
        self.run_collect()
        before = self.saved("2310")
        with database(self.source) as conn:
            saved = json.loads(conn.execute("SELECT snapshot_json FROM fb_video_task").fetchone()[0])
        saved["material"]["drama_name"] = "Now resolved title"
        self.change("UPDATE fb_video_task SET snapshot_json=?", (json.dumps(saved),))
        self.assertEqual(self.run_collect(LATER)["status"], "complete")
        after = self.saved("2310")
        for field in ("identity_json", "evidence_json", "evidence_hash", "publications_json", "frozen_at"):
            self.assertEqual(before[field], after[field])
        self.assertNotEqual(before["observed_hash"], after["observed_hash"])
        row = next(r for r in self.read(LATER)[0] if r["site_id"] == "2310")
        self.assertEqual(row["owner"], "creator")
        self.assertEqual(row["effect_source"], dict(adset_id="999", ad_id="55"))
        self.assertEqual(self.run_collect(LATER)["sources"]["2310"]["changed"], 0)

    def test_prior_title_only_conflict_recovers_but_other_evidence_does_not(self):
        self.run_collect()
        changed = copy.deepcopy(self.snapshot)
        changed["material"]["drama_name"] = "Refreshed label"
        self.change("UPDATE fb_video_task SET snapshot_json=?", (json.dumps(changed),))
        # Reproduce the previously deployed whole-evidence comparison.
        with patch.object(fb, "_display_title_refresh", return_value=False):
            self.run_collect(LATER)
        before = self.saved("2310")
        self.assertEqual(before["error_code"], "frozen_evidence_changed")
        self.assertEqual(self.run_collect(LATER)["status"], "complete")
        self.assertEqual(before["identity_json"], self.saved("2310")["identity_json"])
        changed["actor"]["user_id"] = "editor"
        self.change("UPDATE fb_video_task SET snapshot_json=?", (json.dumps(changed),))
        self.run_collect(LATER)
        self.assertEqual(self.saved("2310")["status"], "conflict")

    def test_title_refresh_cannot_clear_confirmed_post_change(self):
        self.run_collect()
        changed = copy.deepcopy(self.snapshot)
        changed["material"]["drama_name"] = "Refreshed label"
        self.change("UPDATE fb_video_task SET snapshot_json=?,graph_post_id='999_999'", (json.dumps(changed),))
        self.run_collect(LATER)
        self.assertEqual(self.saved("2310")["error_code"], "confirmed_publication_changed")
        self.change("UPDATE fb_video_task SET graph_post_id='999_101'")
        self.run_collect(LATER)
        self.assertEqual(self.saved("2310")["status"], "conflict")

    def test_title_refresh_cannot_change_frozen_campaign_title_or_ids(self):
        self.run_collect()
        for section, field, value in (("attribution", "drama_name", "New campaign title"),
                                       ("material", "material_id", "another-material"),
                                       ("page", "page_id", "another-page")):
            with self.subTest(section=section, field=field):
                changed = copy.deepcopy(self.snapshot)
                changed["material"]["drama_name"] = "Refreshed label"
                changed[section][field] = value
                self.change("UPDATE fb_video_task SET snapshot_json=?", (json.dumps(changed),))
                self.run_collect(LATER)
                self.assertEqual(self.saved("2310")["status"], "conflict")

    def test_missing_manual_label_recovers_without_source_edits(self):
        self.manual_drama_label("", "none")
        with patch.object(fb, "identity_new", side_effect=fb.AttributionError("identity_field_invalid")):
            self.run_collect()
        before = self.saved("2310")
        self.assertEqual(before["status"], "unresolved")
        self.assertEqual(self.run_collect(LATER)["status"], "complete")
        after = self.saved("2310")
        self.assertEqual(after["status"], "frozen")
        self.assertEqual(before["evidence_hash"], after["evidence_hash"])
        self.assertEqual(before["publications_json"], after["publications_json"])

    def add_pool_source(self, kind="group_pool"):
        with database(self.source) as conn:
            conn.execute("ALTER TABLE fb_video_task ADD COLUMN source_kind TEXT DEFAULT 'manual'")
            conn.execute("ALTER TABLE fb_video_task ADD COLUMN pool_instance_id TEXT DEFAULT ''")
            saved = copy.deepcopy(self.snapshot)
            item = dict(id=7, tenant_key="tenant-A", material_id="55", added_by="editor",
                        task_id=NEW_ID, batch_id="batch", created_at_utc=CREATED)
            if kind == "group_pool":
                saved[kind] = dict(run_id=3)
                write_table(conn, "fb_group_pool_item", [item], ("id",))
                write_table(conn, "fb_group_pool_reservation", [dict(tenant_key="tenant-A", material_id="55",
                    item_id=7, run_id=3, task_id=NEW_ID)], ("item_id", "run_id"))
                write_table(conn, "fb_group_pool_run", [dict(id=3, tenant_key="tenant-A", batch_id="batch")], ("id",))
            else:
                saved[kind] = dict(item_id=7, config_instance_id="pool-config")
                item.update(page_id="999", config_instance_id="pool-config")
                write_table(conn, "fb_video_pool_item", [item], ("id",))
            conn.execute("UPDATE fb_video_task SET source_kind=?,pool_instance_id='pool-config',snapshot_json=?",
                         (kind, json.dumps(saved)))

    def test_pool_owner_repairs_existing_frozen_history_without_changing_publisher_evidence(self):
        self.run_collect()
        before = self.saved("2310")
        self.add_pool_source()
        result = self.run_collect(LATER)
        self.assertEqual(result["status"], "complete")
        after = self.saved("2310")
        for key in ("identity_json", "evidence_json", "evidence_hash", "publications_json", "frozen_at"):
            self.assertEqual(before[key], after[key])
        new = next(row for row in self.read(LATER)[0] if row["site_id"] == "2310")
        self.assertEqual(new["owner"], "editor")
        self.assertEqual((new["link_type"], new["link_type_label"]), ("group_pool", "组素材池"))
        self.assertEqual(new["sub_user_id"], "248")
        self.assertEqual(len(new["publications"]), 1)
        self.change("UPDATE drama_admin_user SET name='Renamed',tenant_key='elsewhere' WHERE user_id='editor'", path=self.users)
        self.run_collect(LATER)
        self.assertEqual(next(row for row in self.read(LATER)[0] if row["site_id"] == "2310")["owner_label"], "编辑人")

    def test_page_pool_uses_exact_item_uploader(self):
        self.add_pool_source("pool")
        self.run_collect()
        new = next(row for row in self.read()[0] if row["site_id"] == "2310")
        self.assertEqual(new["owner"], "editor")
        self.assertEqual((new["link_type"], new["link_type_label"]), ("pool", "Page 素材池"))

    def test_pool_breakdown_preserves_totals_filters_csv_and_visibility(self):
        from features.social_analytics import report
        self.add_pool_source()
        self.run_collect()
        before = self.saved("2310")
        catalog, errors, metadata = self.read()
        self.assertFalse(errors)
        metrics = [dict(platform="facebook", site_id=row["site_id"], campaign_id=row["key"][0],
                        date="2026-10-19", clicks=11, views=17, installs=3, conversions=1,
                        revenue_cents=123, refund_cents=2) for row in catalog]
        actor = dict(tenant_key="tenant-A", user_id="creator", role="admin")
        query = dict(start=["2026-10-19"], end=["2026-10-19"], platform=["facebook"],
                     group_by=["link_type"])

        def build(rows, user=actor, **filters):
            return report.summarize(rows, metrics, user, report.parameters(dict(query, **filters)),
                                    NOW, source_metadata=metadata)

        result = build(catalog)
        legacy = copy.deepcopy(catalog)
        for row in legacy:
            if row["site_id"] == "2310":
                row.update(link_type="manual", link_type_label="手动发布")
        self.assertEqual(result["totals"], build(legacy)["totals"])
        self.assertTrue(result["quality"]["complete"])
        self.assertEqual({row["link_type"] for row in result["all_rows"]}, {"auto_template", "group_pool"})
        pool = build(catalog, link_type=["group_pool"])
        self.assertEqual(pool["totals"]["published_count"], 1)
        self.assertEqual(pool["totals"]["links"], 1)
        self.assertEqual(pool["totals"]["revenue_cents"], 123)
        self.assertEqual(pool["totals"]["clicks"], 11)
        self.assertEqual(build(catalog, link_type=["manual"])["totals"]["published_count"], 0)
        self.assertIn("组素材池", report.csv_export(pool).decode("utf-8-sig"))
        self.assertIn(dict(value="group_pool", label="组素材池"),
                      report.options(catalog, actor)["options"]["link_type"])
        self.assertEqual(build(catalog, dict(actor, role="user"))["totals"]["published_count"], 1)
        self.assertEqual(build(catalog, dict(actor, tenant_key="elsewhere"))["all_rows"], [])
        self.assertEqual(before, self.saved("2310"))

    def test_pool_binding_mismatch_does_not_fall_back_to_scheduler(self):
        self.add_pool_source()
        self.change("UPDATE fb_group_pool_reservation SET item_id=8")
        self.assertEqual(self.run_collect()["status"], "partial")
        new = next(row for row in self.read()[0] if row["site_id"] == "2310")
        self.assertEqual(new["owner"], "")
        self.assertEqual(len(new["publications"]), 1)

    def test_pool_owner_change_is_sticky_conflict(self):
        self.add_pool_source()
        self.run_collect()
        self.change("UPDATE fb_group_pool_item SET added_by='runner'")
        self.run_collect(LATER)
        self.assertEqual(next(row for row in self.read(LATER)[0] if row["site_id"] == "2310")["owner"], "")
        self.change("UPDATE fb_group_pool_item SET added_by='editor'")
        self.run_collect(LATER)
        self.assertEqual(next(row for row in self.read(LATER)[0] if row["site_id"] == "2310")["owner"], "")

    def test_unknown_pool_task_gains_owner_but_no_success(self):
        self.add_pool_source()
        self.change("UPDATE fb_video_task SET status='unknown',unknown_outcome=1")
        self.run_collect()
        new = next(row for row in self.read()[0] if row["site_id"] == "2310")
        self.assertEqual(new["owner"], "editor")
        self.assertFalse(new["publications"])

    def test_pool_missing_or_cross_tenant_owner_remains_unassigned(self):
        self.add_pool_source()
        self.change("UPDATE drama_admin_user SET tenant_key='tenant-B' WHERE user_id='editor'", path=self.users)
        self.run_collect()
        self.assertEqual(next(row for row in self.read()[0] if row["site_id"] == "2310")["owner"], "")

    def test_initial_empty_new_source_is_complete_not_failure(self):
        self.change("DELETE FROM fb_video_task")
        self.change("DELETE FROM fb_video_link")
        result = self.run_collect()
        self.assertEqual(result["sources"]["2310"]["count"], 0)
        self.assertEqual(self.read()[2]["facebook:2310"]["state"], "complete")

    def test_repeat_freeze_and_directory_changes_do_not_reassign(self):
        self.run_collect()
        before = self.saved()
        self.change("UPDATE drama_admin_user SET tenant_key='tenant-OTHER',name='Changed' WHERE user_id='creator'", path=self.users)
        result = self.run_collect(now=LATER)
        self.assertEqual(result["sources"]["2049"]["changed"], 0)
        self.assertEqual(self.saved(), before)
        catalog = self.read(now=LATER)[0]
        self.assertTrue(all(row["tenant"] == "tenant-A" and row["owner_label"] == "郜远" for row in catalog))

    def test_current_editor_and_manual_runner_do_not_replace_old_creator(self):
        self.change("UPDATE fb_auto_template_version SET created_by='runner' WHERE version=7")
        self.run_collect()
        old = next(row for row in self.read()[0] if row["site_id"] == "2049")
        self.assertEqual(old["owner"], "creator")
        self.assertEqual(old["link_type"], "auto_template")

    def test_template_first_version_mismatch_unresolved_and_no_248_fallback(self):
        self.change("UPDATE fb_auto_template_version SET created_by='editor' WHERE version=1")
        result = self.run_collect()
        self.assertEqual(result["sources"]["2049"]["conflicts"], 1)
        old = next(row for row in self.read()[0] if row["site_id"] == "2049")
        self.assertEqual(old["owner"], "")
        self.assertEqual(old["owner_label"], "待归属")

    def test_unmapped_creator_does_not_default_to_248(self):
        self.change("DELETE FROM drama_admin_user WHERE user_id='creator'", path=self.users)
        self.run_collect()
        self.assertTrue(all(row["owner"] == "" for row in self.read()[0]))

    def test_legacy_creator_across_tenants_is_ambiguous_but_new_explicit_tenant_is_valid(self):
        self.change("INSERT INTO drama_admin_user VALUES('creator','tenant-B','Another')", path=self.users)
        self.run_collect()
        catalog = {row["site_id"]: row for row in self.read()[0]}
        self.assertEqual(catalog["2049"]["owner"], "")
        self.assertEqual(catalog["2310"]["owner"], "creator")
        self.assertEqual(catalog["2310"]["tenant"], "tenant-A")

    def test_wrong_new_batch_tenant_does_not_join_by_owner_alone(self):
        self.change("UPDATE fb_video_batch SET tenant_key='tenant-B'")
        self.run_collect()
        new = next(row for row in self.read()[0] if row["site_id"] == "2310")
        self.assertEqual(new["owner"], "")

    def test_new_snapshot_actor_and_link_must_agree(self):
        for mutation in (
                lambda saved: saved["actor"].update(user_id="runner"),
                lambda saved: saved["attribution"].update(sub_user_id="999"),
                lambda saved: saved["material"].update(content_id="other")):
            with self.subTest(mutation=mutation):
                saved = copy.deepcopy(self.snapshot)
                mutation(saved)
                self.change("UPDATE fb_video_task SET snapshot_json=?", (json.dumps(saved),))
                self.run_collect()
                self.assertEqual(self.saved("2310")["status"], "unresolved")

    def test_new_link_mismatch_and_duplicate_query_rejected(self):
        bad = long_url("2310", NEW_ID) + "&af_c_id=another"
        self.change("UPDATE fb_video_task SET long_url=?", (bad,))
        self.change("UPDATE fb_video_link SET long_url=?", (bad,))
        self.run_collect()
        self.assertEqual(self.saved("2310")["status"], "unresolved")

    def test_case_sensitive_campaign_id_and_exact_path(self):
        with self.assertRaises(fb.AttributionError):
            fb.parse_link(long_url("2310", "ABC"), "2310", "abc")
        with self.assertRaises(fb.AttributionError):
            fb.parse_link(long_url("2049", "1").replace("/ads/0/", "/ads/101/"), "2049", "1")
        self.assertEqual(fb.parse_link(long_url("2310", "AbC"), "2310", "AbC")["af_c_id"], "AbC")

    def test_published_confirmation_uses_terminal_time_not_created(self):
        self.change("UPDATE fb_video_task SET updated_at_utc='2026-10-20T03:00:00Z'")
        self.run_collect()
        new = next(row for row in self.read()[0] if row["site_id"] == "2310")
        self.assertEqual(new["publications"][0]["date"], "2026-10-20")

    def test_submitted_and_unknown_never_count_as_published(self):
        self.change("UPDATE fb_auto_task SET status='submitted'")
        self.change("UPDATE fb_video_task SET status='unknown',unknown_outcome=1")
        self.run_collect()
        self.assertTrue(all(not row["publications"] for row in self.read()[0]))

    def test_legacy_published_requires_matching_ledger(self):
        self.change("UPDATE fb_auto_publish_ledger SET graph_post_id='999_777'")
        self.run_collect()
        old = next(row for row in self.read()[0] if row["site_id"] == "2049")
        self.assertFalse(old["publications"])
        self.assertEqual(old["owner"], "")

    def test_late_ledger_reconciliation_keeps_task_completion_date(self):
        self.change("UPDATE fb_auto_publish_ledger SET updated_at_utc=?", (LATER,))
        self.assertEqual(self.run_collect()["status"], "complete")
        before = self.saved()
        self.assertEqual(json.loads(before["publications_json"])[0]["date"], PUBLISHED[:10])
        self.change("UPDATE fb_auto_publish_ledger SET updated_at_utc='2026-10-22T03:00:00Z'")
        self.assertEqual(self.run_collect(LATER)["status"], "complete")
        self.assertEqual(self.saved()["publications_json"], before["publications_json"])

    def mark_old_time_conflict(self):
        self.change("UPDATE fb_auto_publish_ledger SET updated_at_utc=?", (LATER,))
        self.run_collect()
        self.change("UPDATE social_facebook_identity SET status='conflict',"
                    "error_code='publication_time_mismatch',publications_json='[]' WHERE site_id='2049'",
                    path=self.ledger)
        return self.saved()

    def test_obsolete_time_conflict_recovers_without_reassigning_owner(self):
        before = self.mark_old_time_conflict()
        self.assertEqual(self.run_collect(LATER)["status"], "complete")
        after = self.saved()
        self.assertEqual(after["status"], "frozen")
        self.assertEqual(json.loads(after["publications_json"])[0]["date"], PUBLISHED[:10])
        for field in ("identity_json", "evidence_json", "evidence_hash", "frozen_at"):
            self.assertEqual(after[field], before[field])

    def test_time_conflict_recovery_still_rejects_changed_evidence_or_receipts(self):
        for statement in (
            "UPDATE fb_auto_publish_ledger SET graph_post_id='999_777'",
            "UPDATE fb_auto_publish_ledger SET graph_post_id='999_100',unknown_outcome=1",
            "UPDATE fb_auto_publish_ledger SET unknown_outcome=0,status='unknown'",
            "UPDATE fb_auto_publish_ledger SET status='published',page_id='888'",
            "UPDATE fb_auto_publish_ledger SET page_id='999',material_id='66'",
            "UPDATE fb_auto_task SET completed_at_utc=''",
        ):
            with self.subTest(statement=statement):
                self.change("UPDATE fb_auto_publish_ledger SET graph_post_id='999_100',"
                            "unknown_outcome=0,status='published',page_id='999',material_id='55'")
                self.change("UPDATE fb_auto_task SET completed_at_utc=?", (PUBLISHED,))
                self.mark_old_time_conflict()
                self.change(statement)
                self.run_collect(LATER)
                self.assertEqual(self.saved()["status"], "conflict")

    def test_time_conflict_does_not_recover_if_frozen_evidence_drifted(self):
        self.mark_old_time_conflict()
        self.change("UPDATE fb_auto_template SET created_by='editor'")
        self.run_collect(LATER)
        self.assertEqual(self.saved()["status"], "conflict")

    def test_other_conflicts_are_not_cleared_by_valid_late_receipt(self):
        self.mark_old_time_conflict()
        self.change("UPDATE social_facebook_identity SET error_code='frozen_evidence_changed' "
                    "WHERE site_id='2049'", path=self.ledger)
        self.run_collect(LATER)
        self.assertEqual(self.saved()["status"], "conflict")

    def test_time_conflict_with_previous_evidence_drift_remains_held(self):
        self.mark_old_time_conflict()
        self.change("UPDATE social_facebook_identity SET observed_hash='different' "
                    "WHERE site_id='2049'", path=self.ledger)
        self.run_collect(LATER)
        self.assertEqual(self.saved()["status"], "conflict")

    def test_changed_task_completion_date_preserves_frozen_fact(self):
        self.run_collect()
        before = self.saved()
        self.change("UPDATE fb_auto_task SET completed_at_utc=?", (LATER,))
        self.run_collect(LATER)
        after = self.saved()
        self.assertEqual(after["status"], "conflict")
        self.assertEqual(after["error_code"], "confirmed_publication_changed")
        self.assertEqual(after["publications_json"], before["publications_json"])

    def test_missing_completion_time_is_not_replaced_with_today(self):
        for value in (None, "", "invalid"):
            with self.subTest(value=value):
                self.change("UPDATE fb_auto_task SET completed_at_utc=?", (value,))
                self.run_collect(LATER)
                self.assertFalse(json.loads(self.saved()["publications_json"]))
                self.assertNotEqual(self.saved()["status"], "frozen")

    def test_pending_task_can_gain_confirmed_fact_without_reassigning_owner(self):
        self.change("UPDATE fb_video_task SET status='queued',graph_post_id=''")
        self.run_collect()
        before = self.saved("2310")
        self.change("DELETE FROM drama_admin_user WHERE user_id='creator'", path=self.users)
        self.change("UPDATE fb_video_task SET status='published',graph_post_id='999_101',updated_at_utc=?", (PUBLISHED,))
        self.run_collect(now=LATER)
        after = self.saved("2310")
        self.assertEqual(before["identity_json"], after["identity_json"])
        self.assertEqual(after["status"], "frozen")
        self.assertEqual(len(json.loads(after["publications_json"])), 1)

    def test_identity_drift_is_sticky_conflict_preserves_original_evidence(self):
        self.run_collect()
        before = self.saved()
        self.change("UPDATE fb_auto_template SET created_by='editor'")
        self.run_collect(now=LATER)
        after = self.saved()
        self.assertEqual(after["status"], "conflict")
        self.assertEqual(after["identity_json"], before["identity_json"])
        self.assertEqual(after["evidence_hash"], before["evidence_hash"])
        self.assertNotEqual(after["observed_hash"], before["observed_hash"])
        self.change("UPDATE fb_auto_template SET created_by='creator'")
        self.run_collect(now=LATER)
        self.assertEqual(self.saved()["status"], "conflict")
        self.assertEqual(next(row for row in self.read(now=LATER)[0] if row["site_id"] == "2049")["owner"], "")

    def test_confirmed_fact_mutation_does_not_silently_rewrite_history(self):
        self.run_collect()
        before = self.saved("2310")
        self.change("UPDATE fb_video_task SET graph_post_id='999_888'")
        self.run_collect(now=LATER)
        after = self.saved("2310")
        self.assertEqual(after["status"], "conflict")
        self.assertEqual(after["publications_json"], before["publications_json"])

    def test_deleted_record_remains_conflict_not_removed(self):
        self.run_collect()
        self.change("DELETE FROM fb_auto_task")
        self.run_collect(now=LATER)
        self.assertEqual(self.saved()["error_code"], "source_record_missing")

    def test_unresolved_can_freeze_after_evidence_becomes_unique(self):
        self.change("DELETE FROM drama_admin_user WHERE user_id='creator'", path=self.users)
        self.run_collect()
        self.assertEqual(self.saved()["frozen_at"], "")
        self.change("INSERT INTO drama_admin_user VALUES('creator','tenant-A','郜远')", path=self.users)
        self.run_collect(now=LATER)
        self.assertEqual(self.saved()["status"], "frozen")
        self.assertEqual(self.saved()["frozen_at"], LATER)

    def test_failure_keeps_prior_snapshot_marks_stale_and_other_site_survives(self):
        self.run_collect()
        before = self.saved()
        self.change("DROP TABLE fb_auto_template_version")
        result = self.run_collect(now=LATER)
        self.assertEqual(result["sources"]["2049"]["status"], "stale")
        self.assertEqual(result["sources"]["2310"]["status"], "complete")
        self.assertEqual(self.saved(), before)
        catalog, errors, meta = self.read(now=LATER)
        self.assertEqual(len(catalog), 2)
        self.assertFalse(errors)
        self.assertEqual(meta["facebook:2049"]["freshness"], "stale")
        self.assertEqual(meta["facebook:2049"]["state"], "partial")
        self.assertEqual(meta["facebook:2310"]["state"], "complete")

    def test_user_query_failure_not_no_relationship(self):
        self.run_collect()
        self.change("DROP TABLE drama_admin_user", path=self.users)
        result = self.run_collect(now=LATER)
        self.assertTrue(all(value["status"] == "stale" for value in result["sources"].values()))
        self.assertTrue(all(row["owner"] == "creator" for row in self.read(now=LATER)[0]))

    def test_first_query_failure_unavailable_and_missing_db_is_not_created(self):
        missing = self.root / "does-not-exist.sqlite3"
        fb.collect(missing, self.users, self.ledger, now=NOW)
        catalog, errors, meta = self.read()
        self.assertFalse(catalog)
        self.assertEqual(set(errors), {"facebook:2049", "facebook:2310"})
        self.assertTrue(all(value["state"] == "unavailable" for value in meta.values()))
        self.assertFalse(missing.exists())

    def test_freshness_five_minutes_and_clock_skew(self):
        self.run_collect()
        self.assertEqual(self.read("2026-10-20T09:05:00Z")[2]["facebook:2049"]["state"], "complete")
        for now in ("2026-10-20T09:05:01Z", "2026-10-20T08:59:59Z"):
            self.assertEqual(self.read(now)[2]["facebook:2049"]["freshness"], "stale")
            self.assertEqual(len(self.read(now)[0]), 2)

    def test_atomic_failure_rolls_back_rows_but_records_stale_attempt(self):
        self.run_collect()
        before = self.saved()
        self.change("UPDATE fb_auto_template SET created_by='editor'")
        original = fb._upsert_record

        def fail_second(conn, site, record, users, now):
            if site == "2310":
                raise RuntimeError("simulated interrupted collection")
            return original(conn, site, record, users, now)

        with patch.object(fb, "_upsert_record", fail_second):
            with self.assertRaises(RuntimeError):
                self.run_collect(now=LATER)
        self.assertEqual(self.saved(), before)
        self.assertTrue(all(value["freshness"] == "stale" for value in self.read(now=LATER)[2].values()))

    def test_sources_and_api_reader_do_not_mutate_databases(self):
        before = {path: hashlib.sha256(path.read_bytes()).hexdigest() for path in (self.source, self.users)}
        self.run_collect()
        self.run_collect(now=LATER)
        after = {path: hashlib.sha256(path.read_bytes()).hexdigest() for path in before}
        self.assertEqual(before, after)
        ledger_hash = hashlib.sha256(self.ledger.read_bytes()).hexdigest()
        self.read(now=LATER)
        self.assertEqual(ledger_hash, hashlib.sha256(self.ledger.read_bytes()).hexdigest())

    def test_reader_does_not_create_missing_ledger(self):
        self.assertEqual(len(self.read()[1]), 2)
        self.assertFalse(self.ledger.exists())

    def test_ledger_and_lock_cannot_be_source_database(self):
        with self.assertRaises(fb.AttributionError):
            fb.collect(self.source, self.users, self.source, now=NOW)
        with self.assertRaises(fb.AttributionError):
            self.run_collect(lock_path=self.users)

    def test_lock_rejects_concurrent_collector_and_releases_after_failure(self):
        lock = self.root / "lock"
        with fb.collector_lock(lock):
            with self.assertRaisesRegex(fb.AttributionError, "collector_busy"):
                self.run_collect(lock_path=lock)
        self.assertEqual(self.run_collect(lock_path=lock)["status"], "complete")

    def test_same_campaign_id_different_sites_remains_site_scoped(self):
        self.run_collect()
        with database(self.ledger) as conn:
            rows = conn.execute("SELECT site_id,identity_json FROM social_facebook_identity").fetchall()
            for site, payload in rows:
                identity = json.loads(payload)
                identity["key"][0] = "SameCaseID"
                conn.execute("UPDATE social_facebook_identity SET identity_json=? WHERE site_id=?",
                             (json.dumps(identity), site))
        catalog = self.read()[0]
        self.assertEqual(len({(row["site_id"], row["key"][0]) for row in catalog}), 2)
        self.assertEqual(len({row["link_id"] for row in catalog}), 2)

    def test_foreign_ledger_version_fails_closed(self):
        self.run_collect()
        self.change("UPDATE social_facebook_schema SET version='future-v99'", path=self.ledger)
        self.assertEqual(len(self.read()[1]), 2)

    def test_foreign_row_version_fails_collector_without_claiming_success(self):
        self.run_collect()
        self.change("UPDATE social_facebook_identity SET version='unknown' WHERE site_id='2049'", path=self.ledger)
        with self.assertRaisesRegex(fb.AttributionError, "ledger_version_unsupported"):
            self.run_collect(now=LATER)
        self.assertEqual(self.read(now=LATER)[2]["facebook:2310"]["freshness"], "stale")

    def test_unrecognized_publication_status_is_pending_not_false_zero(self):
        self.change("UPDATE fb_video_task SET status='new-unrecognized-status'")
        self.run_collect()
        self.assertEqual(self.saved("2310")["error_code"], "publication_status_invalid")
        self.assertEqual(self.read()[2]["facebook:2310"]["state"], "partial")

    def test_cli_reports_safe_failure_exit_status(self):
        from contextlib import redirect_stdout
        from io import StringIO
        from scripts.social_facebook_attribution import main
        output = StringIO()
        with redirect_stdout(output):
            status = main(["--fb-db", str(self.root / "missing"), "--users-db", str(self.users),
                           "--ledger", str(self.ledger)])
        payload = json.loads(output.getvalue())
        self.assertEqual(status, 1)
        self.assertEqual(payload["status"], "partial")
        self.assertNotIn(str(self.root), output.getvalue())
        self.assertNotIn("creator", output.getvalue())

    def test_confirmed_conflict_keeps_fact_for_shared_pending_count(self):
        self.run_collect()
        self.change("UPDATE fb_auto_template SET created_by='editor'")
        self.run_collect(now=LATER)
        row = next(row for row in self.read(now=LATER)[0] if row["site_id"] == "2049")
        self.assertEqual(row["owner"], "")
        self.assertEqual(len(row["publications"]), 1)

    def test_post_object_deduplication_is_scoped_to_page_and_normalized(self):
        captured, _ = fb.source_snapshot(self.source)
        first = captured["2310"][0]
        first["facts"]["graph_post_id"] = "101"
        normalized = fb.publications("2310", first)[0]["id"]
        first["facts"]["graph_post_id"] = "999_101"
        self.assertEqual(fb.publications("2310", first)[0]["id"], normalized)
        first["evidence"]["task"]["page_id"] = "888"
        first["facts"]["graph_post_id"] = "101"
        self.assertNotEqual(fb.publications("2310", first)[0]["id"], normalized)
        first["facts"]["graph_post_id"] = "999_101"
        with self.assertRaisesRegex(fb.AttributionError, "publication_page_mismatch"):
            fb.publications("2310", first)

    @unittest.skipIf(os.name == "nt", "POSIX file permissions")
    def test_private_ledger_and_lock_do_not_change_parent_permissions(self):
        original = stat.S_IMODE(self.root.stat().st_mode)
        self.run_collect()
        for path in (self.ledger, self.ledger.with_suffix(".collector.lock")):
            self.assertEqual(stat.S_IMODE(path.stat().st_mode), 0o600)
        self.assertEqual(stat.S_IMODE(self.root.stat().st_mode), original)

    def test_unsupported_or_malformed_snapshot_fails_one_record(self):
        self.change("UPDATE fb_video_task SET snapshot_json='[]'")
        result = self.run_collect()
        self.assertEqual(result["sources"]["2049"]["status"], "complete")
        self.assertEqual(result["sources"]["2310"]["status"], "partial")

    @unittest.skipIf(os.name == "nt", "POSIX descriptor locks")
    def test_collect_does_not_open_or_close_sqlite_owned_sidecars(self):
        original = fb._private_open
        def safe(path):
            self.assertFalse(str(path).endswith(('-wal', '-shm')),
                             'closing a sidecar FD can release SQLite locks')
            return original(path)
        with patch.object(fb, '_private_open', side_effect=safe):
            self.assertEqual(self.run_collect()['status'], 'complete')

    @unittest.skipIf(os.name == "nt", "POSIX descriptor locks")
    def test_sidecar_permission_tightening_keeps_existing_process_lock(self):
        import fcntl
        import subprocess
        import sys
        path = self.root / 'guard-shm'
        path.write_bytes(b'lock evidence')
        path.chmod(0o666)
        with path.open('r+b') as handle:
            fcntl.lockf(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
            fb._tighten_sidecar_mode(path)
            script = """import fcntl,sys
h=open(sys.argv[1],'r+b')
try: fcntl.lockf(h,fcntl.LOCK_EX|fcntl.LOCK_NB)
except BlockingIOError: sys.exit(0)
sys.exit(1)
"""
            self.assertEqual(subprocess.run([sys.executable, '-c', script, str(path)],
                                            timeout=3).returncode, 0)
        self.assertEqual(stat.S_IMODE(path.stat().st_mode), 0o600)
        self.assertEqual(path.read_bytes(), b'lock evidence')


if __name__ == "__main__":
    unittest.main()
