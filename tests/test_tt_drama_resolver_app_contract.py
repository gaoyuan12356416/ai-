from pathlib import Path
import unittest


ROOT = Path(__file__).resolve().parents[1]


class ResolverAppContractTests(unittest.TestCase):
    def test_public_route_precedes_authenticated_routes(self):
        source = (ROOT / "app.py").read_text(encoding="utf-8")
        resolver_route = 'parsed.path == "/api/public/tt-drama/resolve"'
        self.assertIn(resolver_route, source)
        self.assertLess(
            source.index(resolver_route),
            source.index('parsed.path == "/api/auth/status"'),
        )
        self.assertIn("self._dispatch_tt_drama_resolver(parsed)", source)

    def test_json_response_supports_observability_headers(self):
        source = (ROOT / "app.py").read_text(encoding="utf-8")
        self.assertIn(
            "def json_response(handler, status_code, payload, no_store=False, extra_headers=None):",
            source,
        )
        self.assertIn('"X-TT-Drama-Cache": cache_state', source)
        self.assertIn('"Server-Timing": "tt-drama-resolver;dur=%.2f"', source)

    def test_w2a_cache_is_explicitly_activated_without_leaking_internal_fields(self):
        source = (ROOT / "app.py").read_text(encoding="utf-8")
        drop_in = (
            ROOT / "deploy" / "drama-material-api-tt-drama-resource.conf"
        ).read_text(encoding="utf-8")
        self.assertIn(
            "Environment=TT_DRAMA_RESOURCE_SOURCE=w2a_cache",
            drop_in,
        )
        self.assertIn(
            "Environment=TT_DRAMA_RESOURCE_DB_PATH="
            "/mnt/data-disk/tt-drama-resource-cache/state/resources.sqlite3",
            drop_in,
        )
        self.assertNotIn("UMask=", drop_in)
        self.assertIn(
            "Environment=TT_DRAMA_RESOURCE_LANDING_ID=2049",
            drop_in,
        )
        self.assertIn(
            "TT_DRAMA_RESOURCE_LANDING_ID must be exactly 2049",
            source,
        )
        self.assertIn(
            'logging.error("%s; using mysql failback", exc)',
            source,
        )
        self.assertIn("TT_DRAMA_RESOLVER_PUBLIC_FIELDS", source)
        self.assertIn(
            "for key in TT_DRAMA_RESOLVER_PUBLIC_FIELDS",
            source,
        )

    def test_bridge_fetches_before_building_destination(self):
        source = (ROOT / "static" / "tt-drama-search.js").read_text(
            encoding="utf-8"
        )
        resolver_call = "resolveDrama(contentId, controller.signal)"
        self.assertIn(resolver_call, source)
        self.assertIn("continueLink.removeAttribute(\"href\")", source)
        resolved_at = source.index(resolver_call)
        self.assertLess(
            resolved_at,
            source.index("showDrama(contentId, resolved)", resolved_at),
        )
        self.assertNotIn(
            "contentIdInput.value = normalizeContentId(contentIdInput.value)",
            source,
        )
        self.assertIn("await Promise.race([", source)

    def test_static_and_nginx_csp_allow_only_same_origin_api(self):
        html = (ROOT / "static" / "tt-drama-search.html").read_text(
            encoding="utf-8"
        )
        nginx = (
            ROOT / "deploy" / "nginx" / "tt-drama-search.conf"
        ).read_text(encoding="utf-8")
        for source in (html, nginx):
            self.assertIn("connect-src 'self'", source)
            self.assertIn("https://static-v1.mydramawave.com", source)
            self.assertNotIn("connect-src *", source)
        self.assertIn(
            "location = /api/public/tt-drama/resolve",
            nginx,
        )
        self.assertIn("proxy_set_header X-Real-IP $remote_addr", nginx)
        self.assertIn(
            "location = /api/public/tt-drama/featured",
            nginx,
        )
        self.assertIn(
            "alias /mnt/data-disk/tt-drama-featured/public/current.json",
            nginx,
        )
        featured_location = nginx.split(
            "location = /api/public/tt-drama/featured", 1
        )[1].split("location =", 1)[0]
        self.assertNotIn("proxy_pass", featured_location)
        self.assertIn("public, max-age=300", featured_location)

    def test_tt_is_the_primary_code_aware_page_and_tt_code_stays_compatible(self):
        primary_nginx = (
            ROOT / "deploy" / "nginx" / "tt-drama-search.conf"
        ).read_text(encoding="utf-8")
        code_nginx = (
            ROOT / "deploy" / "nginx" / "tt-drama-code-search.conf"
        ).read_text(encoding="utf-8")
        primary_block = primary_nginx.split("location = /tt {", 1)[1].split(
            "location =", 1
        )[0]

        self.assertEqual(
            (primary_nginx + "\n" + code_nginx).count("location = /tt {"),
            1,
        )
        for entry in (primary_block,code_nginx.split("location = /tt-code {",1)[1].split("location =",1)[0]):
            self.assertIn("root /mnt/data-disk/tt-resource-discovery/current/html;",entry)
            self.assertIn("try_files /$"+"{tt_page_arm}-$tt_discovery_lang.html /$"+"{tt_page_arm}-other.html =503;",entry)
            self.assertIn("sub_filter '__TT_VISIT__' '$request_id';",entry)
            self.assertIn("access_log /var/log/nginx/access.log tt_page;",entry)
            self.assertIn("add_header Set-Cookie $tt_arm_cookie;",entry)
            self.assertIn('add_header Vary "Accept-Language, Cookie" always;',entry)
            self.assertIn('add_header Cache-Control "no-store" always;',entry)
        experiment = (ROOT / "deploy/nginx/tt-landing-experiment.conf").read_text(encoding="utf-8")
        self.assertIn("map $request_id $tt_first_arm",experiment)
        self.assertIn("~^f*[0369c] a;",experiment)
        self.assertIn("~^f*[147ad] b;",experiment)
        self.assertIn("default c;",experiment)
        self.assertRegex(experiment, r"map \$cookie_tt_detail_abc_v1 \$tt_page_arm\s*\{\s*a a;\s*b b;\s*c c;\s*default \$tt_first_arm;")
        self.assertIn('GET "tt_detail_abc_v1=$tt_page_arm; Path=/; Max-Age=31536000; Secure; HttpOnly; SameSite=Lax";',experiment)
        self.assertIn('"tt=abc_$tt_page_arm:$request_id"',experiment)
        self.assertNotIn('$cookie_tt_detail_v1',experiment)
        self.assertNotIn(
            "alias /usr/share/nginx/html/tt-drama-search.html;",
            primary_block,
        )
        self.assertIn('add_header Cache-Control "no-store" always;', primary_block)
        self.assertIn('add_header Pragma "no-cache" always;', primary_block)
        self.assertIn('add_header X-Frame-Options "DENY" always;', primary_block)
        self.assertIn("connect-src 'self'", primary_block)
        self.assertIn("limit_except GET", primary_block)
        self.assertEqual(code_nginx.count("location = /tt-code {"), 1)

        # Old static and API routes stay available as one-step rollback assets.
        self.assertTrue((ROOT / "static" / "tt-drama-search.html").is_file())
        self.assertTrue((ROOT / "static" / "tt-drama-search.js").is_file())
        self.assertIn("location = /tt-drama-search.js", primary_nginx)
        self.assertIn("location = /api/public/tt-drama/resolve", primary_nginx)

    def test_result_link_has_no_seed_href(self):
        html = (ROOT / "static" / "tt-drama-search.html").read_text(
            encoding="utf-8"
        )
        self.assertIn('class="continue" id="continue-link" rel="noreferrer"', html)
        self.assertNotIn('id="continue-link" href="#"', html)

    def test_featured_cards_use_local_cache_and_existing_target_builder(self):
        script = (ROOT / "static" / "tt-drama-search.js").read_text(
            encoding="utf-8"
        )
        html = (ROOT / "static" / "tt-drama-search.html").read_text(
            encoding="utf-8"
        )
        self.assertIn(
            'const FEATURED_PATH = "/api/public/tt-drama/featured"',
            script,
        )
        self.assertIn(
            "const target = createTarget(drama.content_id, search)",
            script,
        )
        self.assertIn('card.dataset.contentId = target.contentId', script)
        self.assertIn("card.dataset.targetUrl = target.url", script)
        self.assertIn('card.href = `#story-${target.contentId}`', script)
        click_handler = script.split(
            'stories.addEventListener("click"', 1
        )[1]
        self.assertLess(
            click_handler.index(
                "resolveDrama(card.dataset.contentId, controller.signal)"
            ),
            click_handler.index(
                "root.location.assign(card.dataset.targetUrl)"
            ),
        )
        self.assertIn('id="recent-note"', html)
        self.assertIn("story-link:focus-visible", html)

    def test_featured_refresh_is_offline_and_data_disk_backed(self):
        service = (
            ROOT / "deploy" / "tt-drama-featured.service"
        ).read_text(encoding="utf-8")
        timer = (
            ROOT / "deploy" / "tt-drama-featured.timer"
        ).read_text(encoding="utf-8")
        self.assertIn("Type=oneshot", service)
        self.assertIn("User=tt-drama-featured", service)
        self.assertIn(
            "EnvironmentFile=/etc/tt-drama-featured.env",
            service,
        )
        self.assertIn("ConditionPathIsMountPoint=/mnt/data-disk", service)
        self.assertIn(
            "ReadWritePaths=/mnt/data-disk/tt-drama-featured/public",
            service,
        )
        self.assertIn("15:30:00 Asia/Shanghai", timer)
        self.assertIn("18:00:00 Asia/Shanghai", timer)
        self.assertIn("Persistent=true", timer)

    def test_tt_code_language_bundle_is_a_separate_static_exact_route(self):
        legacy_nginx = (
            ROOT / "deploy" / "nginx" / "tt-drama-search.conf"
        ).read_text(encoding="utf-8")
        code_nginx = (
            ROOT / "deploy" / "nginx" / "tt-drama-code-search.conf"
        ).read_text(encoding="utf-8")
        location = (
            "location = /api/public/tt-drama/featured-by-language"
        )
        self.assertNotIn(location, legacy_nginx)
        self.assertEqual(code_nginx.count(location), 1)
        language_block = code_nginx.split(location, 1)[1].split(
            "location =",
            1,
        )[0]
        self.assertIn(
            "alias /mnt/data-disk/tt-drama-featured/public/"
            "current-by-language.json",
            language_block,
        )
        self.assertIn("public, max-age=300", language_block)
        self.assertNotIn("proxy_pass", language_block)
        self.assertIn("limit_except GET", language_block)

        # The legacy endpoint remains byte-for-byte routed to the v1 file.
        self.assertIn(
            "location = /api/public/tt-drama/featured",
            legacy_nginx,
        )
        self.assertIn(
            "alias /mnt/data-disk/tt-drama-featured/public/current.json",
            legacy_nginx,
        )


if __name__ == "__main__":
    unittest.main(verbosity=2)
