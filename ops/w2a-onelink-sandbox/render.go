package main

import (
	"bytes"
	"encoding/json"
	"html/template"
	"os"
	"path/filepath"
	"strings"
)

func check(e error) {
	if e != nil {
		panic(e)
	}
}
func main() {
	out := os.Args[1]
	raw, e := os.ReadFile(filepath.Join(out, "web.json"))
	check(e)
	var data struct {
		Title   string
		Sdk     string
		Landing struct {
			Type, PageInfo, Id int
			PixelId, PageEvent string
		}
		Apps   []struct{ AppId string }
		Linkes []map[string]any
	}
	check(json.Unmarshal(raw, &data))
	source, e := os.ReadFile("OneLink-Redirect.html")
	check(e)
	// Only the simulator omits the production pixel, visitor cookies and W2A reporting.
	page := string(source)
	left := strings.Index(page, "  {{if .linkes}}")
	right := strings.Index(page, "  <script>\n  (function")
	if left < 0 || right < left {
		panic("SDK block changed")
	}
	page = page[:left] + "  <script>let link={{.linkes}}</script>\n" + page[right:]
	left = strings.Index(page, "      // Keep the same-origin")
	right = strings.Index(page, "      window.location.replace(target)")
	if left < 0 || right < left {
		panic("report block changed")
	}
	page = strings.Replace(page[:left]+page[right:], "document.cookie || ''", "''", 1)
	parsed := template.Must(template.New("test").Parse(page))
	var html bytes.Buffer
	check(parsed.Execute(&html, map[string]any{"title": data.Title, "linkes": data.Linkes, "apps": data.Apps, "landing": data.Landing}))
	for _, bad := range []string{"<script async", "fetch(", "document.cookie", "ZgotmplZ", "{{", "<img", "<a "} {
		if bytes.Contains(html.Bytes(), []byte(bad)) {
			panic(bad)
		}
	}
	check(os.WriteFile(filepath.Join(out, "index.html"), html.Bytes(), 0644))
}
