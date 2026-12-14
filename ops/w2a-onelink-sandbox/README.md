# OneLink phone test

## Dynamic preview

The live preview uses two exact Nginx paths on the AI host, ending in /go and /web. Each request reads the configured W2A page's public link payload and Pixel identifier. The server always uses the configured HTTPS source. It never follows an incoming URL or forwards user credentials. Both modes use the same attribution and deep-link builders as the templates. The HTML preview omits standalone Pixel events and the W2A click log. Actual visits to the resulting OneLink can count as real clicks.

Append af_dp with the exact content identifier, then c, af_c_id, af_adset, af_adset_id, af_ad, af_ad_id and af_channel as URL-encoded query fields. Without an ID the W2A page chooses its default. An explicit unresolved ID does not fall back to an unrelated title. The source controls the media source, site, pixel, app, OS and model. The AI proxy supplies the real visitor IP and user agent. Never cache the response or log the generated OneLink.

Run `node --test preview.test.mjs` on Node 22. Stage the verified release at /opt/w2a-onelink-preview/current. Supply W2A_SOURCE in the server-only environment file and render preview.nginx.in with the approved path key. Start the dedicated service and verify its loopback port before switching the Nginx include. Verify two distinct dramas and campaigns through both public paths without following the AppsFlyer redirect. Restore the saved Nginx include and reload before stopping the preview service on rollback.

## Previous fixed fixture

This isolated fixture exercises an immediate HTTP redirect and the W2A HTML redirect for the same pre-verified title. Both issue real AppsFlyer requests only when followed. The HTML fixture skips the production SDK, cookies and local reporting. The distinct test campaign names make the two flows identifiable. Neither route changes a published W2A page.

Run `node generate.mjs INPUT_JSON OUT` then `go run render.go OUT` from this directory. Supply private deployment inputs outside Git. The expected fields are a random route key of the form dw-xxxxxxxx, content, title, the validated W2A l/dl/lb values and a dedicated ai_*_test pid. Confirm the actual content ID and nested redirect match before generation. Never supply a saved visitor payload.

Install only OUT/index.html under /usr/share/nginx/w2a-onelink-sandbox/KEY/ and OUT/sandbox.conf as /etc/nginx/default.d/w2a-KEY.conf. Keep web.json out of the web root. Check both destinations are absent first. Save the generated files, checksums and version on the data disk. Run nginx -t and reload nginx. Verify the exact public routes with redirects disabled and browser interception. Confirm the main API is unchanged.

For removal, verify the fixture checksum, move only its include out of default.d, run nginx -t and reload. Verify both routes are gone. The HTML outside the public root can be archived. Do not restore unrelated virtual host configuration.
