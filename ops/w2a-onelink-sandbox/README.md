# OneLink phone test

This isolated fixture exercises an immediate HTTP redirect and the W2A HTML redirect for the same pre-verified title. Both issue real AppsFlyer requests only when followed. The HTML fixture skips the production SDK, cookies and local reporting. The distinct test campaign names make the two flows identifiable. Neither route changes a published W2A page.

Run `node generate.mjs INPUT_JSON OUT` then `go run render.go OUT` from this directory. Supply private deployment inputs outside Git. The expected fields are a random route key of the form dw-xxxxxxxx, content, title, the validated W2A l/dl/lb values and a dedicated ai_*_test pid. Confirm the actual content ID and nested redirect match before generation. Never supply a saved visitor payload.

Install only OUT/index.html under /usr/share/nginx/w2a-onelink-sandbox/KEY/ and OUT/sandbox.conf as /etc/nginx/default.d/w2a-KEY.conf. Keep web.json out of the web root. Check both destinations are absent first. Save the generated files, checksums and version on the data disk. Run nginx -t and reload nginx. Verify the exact public routes with redirects disabled and browser interception. Confirm the main API is unchanged.

For removal, verify the fixture checksum, move only its include out of default.d, run nginx -t and reload. Verify both routes are gone. The HTML outside the public root can be archived. Do not restore unrelated virtual host configuration.
