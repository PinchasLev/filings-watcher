// Server-side page-view logging (visit tracking). A middleware records a row per
// page view so /ops can show engagement — the honest demand signal before any
// monetization. Deliberately privacy-light for people: no IP, no cookie, no cross-day
// identifier; just the path, the referrer's host, a client-kind read of the User-Agent,
// a day-rotating visitor hash, and any utm_source tag. Machines get more attribution:
// the named bot (agents.go) and, for non-human requests only, the hosting provider and
// network (datacenter_ips.go), so AI fetches and bulk harvesters can be told apart.
//
// Best-effort: the row is written off the request path in a goroutine and its error
// is ignored, so analytics can never slow or fail a page render.

package server

import (
	"context"
	"crypto/rand"
	"crypto/sha256"
	"encoding/hex"
	"net"
	"net/http"
	"net/url"
	"strings"
	"sync"
	"time"

	"github.com/PinchasLev/filings-watcher/service/internal/store"
)

// Client kinds recorded per view.
const (
	clientHuman     = "human"
	clientCrawler   = "crawler"
	clientAutomated = "automated"
)

// viewSalt is a per-process random salt folded into the visitor hash so stored
// hashes are not reproducible from (day, IP, UA) alone. Regenerated on restart —
// which at worst mildly fragments a day's unique count across a deploy.
var viewSalt = newSalt()

func newSalt() string {
	b := make([]byte, 16)
	if _, err := rand.Read(b); err != nil {
		return "filings-watcher-fallback-salt"
	}
	return hex.EncodeToString(b)
}

// pageViewLogger is the narrow slice of the store the middleware needs.
type pageViewLogger interface {
	LogPageView(ctx context.Context, v store.PageView) error
}

// logPageViews wraps a handler, recording a view for each GET to a tracked page.
// The write runs off the request path in a goroutine registered on `wg`, so the
// server can drain in-flight writes on shutdown (and tests before temp-dir
// teardown) rather than leaving a detached write to outlive the request.
func logPageViews(s pageViewLogger, wg *sync.WaitGroup, next http.Handler) http.Handler {
	return http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		next.ServeHTTP(w, r)
		if r.Method != http.MethodGet || !isTrackedPage(r.URL.Path) {
			return
		}
		ip := clientIP(r)
		v := store.PageView{
			Path:         r.URL.Path,
			ReferrerHost: referrerHost(r.Referer()),
			ClientKind:   classifyClient(r.UserAgent(), ip),
			VisitorHash:  visitorDayHash(ip, r.UserAgent()),
			ViewedAt:     time.Now().UTC().Format(time.RFC3339),
			Agent:        identifyAgent(r.UserAgent()),
			UTMSource:    utmSource(r.URL.Query().Get("utm_source")),
		}
		// The network is machine attribution: recorded for crawlers and automation so one
		// harvester spread over many addresses shows up as one source, never for a person.
		if v.ClientKind != clientHuman {
			v.Network = networkLabel(ip)
		}
		// Add before launching (on the request path) so Wait can never miss it.
		wg.Add(1)
		go func() {
			defer wg.Done()
			ctx, cancel := context.WithTimeout(context.Background(), 3*time.Second)
			defer cancel()
			_ = s.LogPageView(ctx, v)
		}()
	})
}

// isTrackedPage allowlists the human-facing HTML pages. An allowlist (not an
// exclude-list) keeps bot probes of random paths (/wp-admin, …) out of the log, and
// excludes /health, /static, /api, and /ops (the dashboard itself).
func isTrackedPage(p string) bool {
	switch p {
	case "/", "/live", "/radar", "/insiders", "/filings":
		return true
	}
	return strings.HasPrefix(p, "/companies/") || strings.HasPrefix(p, "/filings/")
}

// utmSource keeps a utm_source value as a short, plain label (ChatGPT tags the links it
// cites utm_source=chatgpt.com), so citation click-throughs count even when the Referer
// is stripped. Anything outside a conservative character set is dropped, not stored.
func utmSource(raw string) string {
	s := strings.ToLower(strings.TrimSpace(raw))
	if len(s) > 64 {
		s = s[:64]
	}
	for _, c := range s {
		if (c < 'a' || c > 'z') && (c < '0' || c > '9') && c != '.' && c != '-' && c != '_' {
			return ""
		}
	}
	return s
}

// referrerHost extracts just the host from a Referer header — enough to see where
// traffic comes from, without logging the full URL or its query string.
func referrerHost(ref string) string {
	if ref == "" {
		return ""
	}
	u, err := url.Parse(ref)
	if err != nil {
		return ""
	}
	return u.Host
}

// clientIP returns the originating client IP, reading X-Forwarded-For (set by the
// Caddy reverse proxy) first, then falling back to RemoteAddr. Used only to compute
// the day-rotating visitor hash — never stored.
func clientIP(r *http.Request) string {
	if xff := r.Header.Get("X-Forwarded-For"); xff != "" {
		if i := strings.IndexByte(xff, ','); i >= 0 {
			return strings.TrimSpace(xff[:i])
		}
		return strings.TrimSpace(xff)
	}
	if host, _, err := net.SplitHostPort(r.RemoteAddr); err == nil {
		return host
	}
	return r.RemoteAddr
}

// visitorDayHash is a salted hash of (day, IP, UA) stored instead of the IP. The day
// component makes it rotate every 24h, so it counts unique visitors within a day
// without following anyone across days. Empty IP yields an empty hash (uncounted).
func visitorDayHash(ip, ua string) string {
	if ip == "" {
		return ""
	}
	day := time.Now().UTC().Format("2006-01-02")
	sum := sha256.Sum256([]byte(viewSalt + "|" + day + "|" + ip + "|" + ua))
	return hex.EncodeToString(sum[:8])
}

// crawlerMarkers are substrings of known indexers, link-preview, and uptime bots.
var crawlerMarkers = []string{
	"bot", "crawl", "spider", "slurp", "bingpreview", "facebookexternalhit",
	"embedly", "quora link preview", "pingdom", "uptimerobot", "statuscake",
	"googlebot", "bingbot", "duckduckbot", "yandex", "baiduspider", "ahrefs", "semrush",
}

// toolMarkers are substrings of programmatic tools / libraries and headless browsers
// — automation, i.e. would-be API consumers.
var toolMarkers = []string{
	"curl", "wget", "python-requests", "python-urllib", "go-http-client", "httpx",
	"okhttp", "java/", "libwww", "postman", "insomnia", "axios", "node-fetch",
	"scrapy", "headless", "phantomjs", "puppeteer", "playwright", "restsharp",
}

// classifyClient buckets a request into human / crawler / automated from its
// User-Agent and client IP. Order matters: self-identifying crawlers first, then
// tool UAs, then the datacenter-IP check (a browser-looking UA from a cloud range is
// a spoofed scraper, not a human), then real browsers; an unknown non-browser UA, or
// an empty one, is automated.
func classifyClient(ua, ip string) string {
	u := strings.ToLower(strings.TrimSpace(ua))
	if u == "" {
		return clientAutomated
	}
	// A named bot first: some AI assistants' live fetchers send a browser-like UA without
	// the word "bot" ("compatible; Perplexity-User/1.0"), and would otherwise read as human.
	if identifyAgent(u) != "" {
		return clientCrawler
	}
	for _, m := range crawlerMarkers {
		if strings.Contains(u, m) {
			return clientCrawler
		}
	}
	for _, m := range toolMarkers {
		if strings.Contains(u, m) {
			return clientAutomated
		}
	}
	// A browser UA from a datacenter/hosting IP is a spoofed scraper, not a visitor.
	if isDatacenterIP(ip) {
		return clientAutomated
	}
	if strings.Contains(u, "mozilla") || strings.Contains(u, "applewebkit") || strings.Contains(u, "gecko") {
		return clientHuman
	}
	return clientAutomated
}
