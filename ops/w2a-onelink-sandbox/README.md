# OneLink phone test

## Direct navigation from the TT Bio page

The isolated TT preview copies the two active TT interfaces at deployment. Its builder checks their asset digests, the shared resolver guard and the selected public site. It reads only common OneLink settings from the verified site once. The browser resolves each selection using the original TT API and verifies the original target before generating a direct OneLink. No intermediary HTML or HTTP redirect is used on exit. The detail, preview and card paths retain their original tap behavior.

Use the entry ending in /tt for the detail view and /tt-a for the card view. A code query preselects a real four-character post code. An af_dp query preselects an exact content ID. Optional test campaign fields apply only to that ID in Search. A new code always keeps its frozen attribution. Neither mode follows a link on load. The preview counts UI actions per tab in sessionStorage. It does not send official TT landing events, W2A clicks or pixel events. Tapping the actual OneLink can count in AppsFlyer. Avoid credentials in any URL.

Run node --test preview.test.mjs tt-direct.test.mjs. Then run node tt-build.mjs DISCOVERY_ROOT WEB_ROOT OUTPUT KEY APPROVED_SITE VERIFIED_CID. Render tt.nginx.in once per arm, replacing KEY, PUBLIC, ARM and ENTRY. Keep the generated files outside Git and the default web root. Test both routes with external navigation intercepted. To remove, verify and withdraw only the new Nginx include, validate configuration and reload. Rebuild if the asset digests, original snapshot or OneLink campaign settings change.

## First-episode test for two selected content IDs

Use the isolated TT detail interface only. Resolve the exact codes again, check the returned content IDs against the server-rendered drama route and use the corresponding episode_1 resources. Keep the originals, source URLs, generated media and deployment settings outside version control. The public site serves the two transcoded episodes to anyone with the test URL.

Run python tt-encode.py OUTPUT INPUT1.mp4 INPUT2.mp4 with verified local inputs. Each corresponding .json contains the keys cid and sha256. The output contains synchronized 2-second HLS segments at 360, 540 and 720 pixels wide and a fast-start mobile MP4. Decode each output and compare durations before serving.

Place dist/hls.light.min.js and LICENSE from the hls.js 1.7.5 npm package as hls.light.min.js and LICENSE.txt under the same immutable asset root. The episode builder verifies both SHA-256 digests. Render tt-vod.nginx.in with the unique asset version and asset root. Serve only these static assets under the existing cached TT asset prefix. Keep the entry page and per-visitor data outside this prefix. Verify repeat requests report edge hits. On the B preview only, permit local and blob media and workers. Run node tt-episode-build.mjs ORIGINAL_B_JS NEW_B_JS ASSET_PREFIX ASSET_ROOT WARM_HINTS_FILE CODE1=CID1 CODE2=CID2. Load the generated map in the Nginx HTTP context and emit add_header Link $tt_episode_pilot_link only in the test detail location. Withdraw this specific map with the test location on rollback. Recheck the two short-code assignments before release. Keep the old B bundle and include for rollback. Run node --test tt-episode.test.mjs tt-direct.test.mjs preview.test.mjs and nginx -t before reloading.

The two detail cards prebuffer their own episodes, keeping the existing direct OneLink. The browser selects native HLS, hls.js with Media Source Extensions, or progressive MP4 playback. A player-only display measures time from pressing play to the first displayed frame and counts waiting events after playback begins, excluding seeks. Check both prebuffered and immediate taps, seeking, close/reopen, poor network recovery and CTA routing. Keep the original layout and clips for all other IDs.

## Dynamic preview

The live preview uses two exact Nginx paths on the AI host, ending in /go and /web. Each request reads the configured W2A page's public link payload and Pixel identifier. The server always uses the configured HTTPS source. It never follows an incoming URL or forwards user credentials. Both modes use the same attribution and deep-link builders as the templates. The HTML preview omits standalone Pixel events and the W2A click log. Actual visits to the resulting OneLink can count as real clicks.

Append af_dp with the exact content identifier, then c, af_c_id, af_adset, af_adset_id, af_ad, af_ad_id and af_channel as URL-encoded query fields. Without an ID the W2A page chooses its default. An explicit unresolved ID does not fall back to an unrelated title. The source controls the media source, site, pixel, app, OS and model. The AI proxy supplies the real visitor IP and user agent. Never cache the response or log the generated OneLink.

Run `node --test preview.test.mjs` on Node 22. Stage the verified release at /opt/w2a-onelink-preview/current. Supply W2A_SOURCE in the server-only environment file and render preview.nginx.in with the approved path key. Start the dedicated service and verify its loopback port before switching the Nginx include. Verify two distinct dramas and campaigns through both public paths without following the AppsFlyer redirect. Restore the saved Nginx include and reload before stopping the preview service on rollback.

## Previous fixed fixture

This isolated fixture exercises an immediate HTTP redirect and the W2A HTML redirect for the same pre-verified title. Both issue real AppsFlyer requests only when followed. The HTML fixture skips the production SDK, cookies and local reporting. The distinct test campaign names make the two flows identifiable. Neither route changes a published W2A page.

Run `node generate.mjs INPUT_JSON OUT` then `go run render.go OUT` from this directory. Supply private deployment inputs outside Git. The expected fields are a random route key of the form dw-xxxxxxxx, content, title, the validated W2A l/dl/lb values and a dedicated ai_*_test pid. Confirm the actual content ID and nested redirect match before generation. Never supply a saved visitor payload.

Install only OUT/index.html under /usr/share/nginx/w2a-onelink-sandbox/KEY/ and OUT/sandbox.conf as /etc/nginx/default.d/w2a-KEY.conf. Keep web.json out of the web root. Check both destinations are absent first. Save the generated files, checksums and version on the data disk. Run nginx -t and reload nginx. Verify the exact public routes with redirects disabled and browser interception. Confirm the main API is unchanged.

For removal, verify the fixture checksum, move only its include out of default.d, run nginx -t and reload. Verify both routes are gone. The HTML outside the public root can be archived. Do not restore unrelated virtual host configuration.
