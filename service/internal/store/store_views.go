package store

import (
	"context"
	"fmt"
	"time"
)

// PathCount is one page and its human view total.
type PathCount struct {
	Path  string
	Count int
}

// CompanyViewCount is one company's human view total, resolved to a name/ticker.
type CompanyViewCount struct {
	CIK         string
	CompanyName string
	Ticker      string
	Count       int
}

// PageView is one recorded view. Agent, UTMSource and Network are attribution: the named
// bot, a utm_source tag, and (non-human requests only) the hosting provider and network.
type PageView struct {
	Path         string
	ReferrerHost string
	ClientKind   string
	VisitorHash  string
	ViewedAt     string
	Agent        string
	UTMSource    string
	Network      string
}

// LabelCount is one label (a network, a referral source) and its view total.
type LabelCount struct {
	Label string
	Count int
}

// AgentCount is one named bot's views over 30 and 7 days.
type AgentCount struct {
	Agent    string // "<purpose>:<name>"
	Views30d int
	Views7d  int
}

// PageViewStats is the engagement summary shown on /ops. Human page views over a few
// trailing windows; unique visitors (distinct day-rotating hashes, so per-day, not
// cross-day) today and over 30 days; the automated and crawler volumes filtered out
// (automated = would-be API/automation demand); and the most-viewed pages and
// companies. No cross-day visitor identity is stored, so there is no returning-visitor
// count by design.
type PageViewStats struct {
	HumanViews24h int
	HumanViews7d  int
	HumanViews30d int
	UniquesToday  int
	Uniques30d    int
	Automated30d  int
	Crawler30d    int
	TopPaths      []PathCount
	TopCompanies  []CompanyViewCount

	// EngagedVisitors30d counts visitor-days with two or more human page views: someone who
	// went past the page they landed on. A far more honest reading than raw views.
	EngagedVisitors30d int
	// SingleHitFilingVisits30d counts human-labelled visitor-days that viewed one /filings/
	// page and nothing else: the signature of a scraper rotating addresses behind a browser
	// User-Agent, which the per-request classifier cannot see.
	SingleHitFilingVisits30d int
	// AIAgents lists the named AI bots (live fetchers, search indexers, training crawlers).
	AIAgents []AgentCount
	// AILivePages are the pages AI assistants fetched live, on a person's behalf.
	AILivePages []PathCount
	// AIReferrals counts arrivals from an AI assistant's citation, by Referer host or
	// utm_source.
	AIReferrals []LabelCount
	// TopNetworks are the busiest non-human sources: provider and network.
	TopNetworks []LabelCount
}

// LogPageView records one page view. Best-effort: the caller runs it off the request
// path and ignores the error, so analytics never affects a page render.
func (s *store) LogPageView(ctx context.Context, v PageView) error {
	_, err := s.db.ExecContext(
		ctx,
		`INSERT INTO page_views (path, referrer_host, client_kind, visitor_day_hash, viewed_at,
		                         agent, utm_source, network)
		 VALUES (?, ?, ?, ?, ?, ?, ?, ?)`,
		v.Path, v.ReferrerHost, v.ClientKind, v.VisitorHash, v.ViewedAt,
		v.Agent, v.UTMSource, v.Network,
	)
	if err != nil {
		return fmt.Errorf("log page view: %w", err)
	}
	return nil
}

// PageViewSummary aggregates the page-view log for /ops. Window cutoffs are computed
// in the application (RFC3339 UTC) and compared as strings, so the query needs no
// database-specific date functions and stays portable.
func (s *store) PageViewSummary(ctx context.Context) (PageViewStats, error) {
	now := time.Now().UTC()
	cutoff := func(d time.Duration) string { return now.Add(-d).Format(time.RFC3339) }
	startOfToday := now.Format("2006-01-02") + "T00:00:00Z"
	cut30 := cutoff(30 * 24 * time.Hour)

	var st PageViewStats
	scalar := func(q, since string) (int, error) {
		var n int
		err := s.db.QueryRowContext(ctx, q, since).Scan(&n)
		return n, err
	}
	const humanViews = `SELECT COUNT(*) FROM page_views WHERE client_kind='human' AND viewed_at >= ?`
	const uniques = `SELECT COUNT(DISTINCT visitor_day_hash) FROM page_views
		WHERE client_kind='human' AND visitor_day_hash <> '' AND viewed_at >= ?`
	const kindViews = `SELECT COUNT(*) FROM page_views WHERE client_kind=? AND viewed_at >= ?`

	var err error
	if st.HumanViews24h, err = scalar(humanViews, cutoff(24*time.Hour)); err != nil {
		return st, fmt.Errorf("human views 24h: %w", err)
	}
	if st.HumanViews7d, err = scalar(humanViews, cutoff(7*24*time.Hour)); err != nil {
		return st, fmt.Errorf("human views 7d: %w", err)
	}
	if st.HumanViews30d, err = scalar(humanViews, cut30); err != nil {
		return st, fmt.Errorf("human views 30d: %w", err)
	}
	if st.UniquesToday, err = scalar(uniques, startOfToday); err != nil {
		return st, fmt.Errorf("uniques today: %w", err)
	}
	if st.Uniques30d, err = scalar(uniques, cut30); err != nil {
		return st, fmt.Errorf("uniques 30d: %w", err)
	}
	if err = s.db.QueryRowContext(ctx, kindViews, "automated", cut30).Scan(&st.Automated30d); err != nil {
		return st, fmt.Errorf("automated 30d: %w", err)
	}
	if err = s.db.QueryRowContext(ctx, kindViews, "crawler", cut30).Scan(&st.Crawler30d); err != nil {
		return st, fmt.Errorf("crawler 30d: %w", err)
	}

	if st.TopPaths, err = s.topPaths(ctx, cut30); err != nil {
		return st, err
	}
	if st.TopCompanies, err = s.topCompanies(ctx, cut30); err != nil {
		return st, err
	}
	if err = s.attribution(ctx, &st, cut30, cutoff(7*24*time.Hour)); err != nil {
		return st, err
	}
	return st, nil
}

// aiReferrerHosts are AI assistants whose citations send visitors here.
const aiReferrerHosts = `('chatgpt.com', 'chat.openai.com', 'www.perplexity.ai', 'perplexity.ai',
	'claude.ai', 'gemini.google.com', 'copilot.microsoft.com')`

// attribution fills the who-is-reading panels: engaged and single-hit humans, AI agents,
// what live AI fetches read, AI citation arrivals, and the busiest non-human networks.
func (s *store) attribution(ctx context.Context, st *PageViewStats, cut30, cut7 string) error {
	err := s.db.QueryRowContext(ctx,
		`SELECT COUNT(*) FROM (
		   SELECT visitor_day_hash FROM page_views
		    WHERE client_kind='human' AND visitor_day_hash <> '' AND viewed_at >= ?
		    GROUP BY visitor_day_hash HAVING COUNT(*) >= 2)`, cut30,
	).Scan(&st.EngagedVisitors30d)
	if err != nil {
		return fmt.Errorf("engaged visitors: %w", err)
	}
	err = s.db.QueryRowContext(ctx,
		`SELECT COUNT(*) FROM (
		   SELECT visitor_day_hash FROM page_views
		    WHERE client_kind='human' AND visitor_day_hash <> '' AND viewed_at >= ?
		    GROUP BY visitor_day_hash
		   HAVING COUNT(*) = 1 AND MAX(path) LIKE '/filings/%')`, cut30,
	).Scan(&st.SingleHitFilingVisits30d)
	if err != nil {
		return fmt.Errorf("single-hit filing visits: %w", err)
	}

	rows, err := s.db.QueryContext(ctx,
		`SELECT agent, COUNT(*), SUM(CASE WHEN viewed_at >= ? THEN 1 ELSE 0 END)
		   FROM page_views WHERE agent LIKE 'ai-%' AND viewed_at >= ?
		  GROUP BY agent ORDER BY 2 DESC, agent`, cut7, cut30)
	if err != nil {
		return fmt.Errorf("ai agents: %w", err)
	}
	for rows.Next() {
		var a AgentCount
		if err := rows.Scan(&a.Agent, &a.Views30d, &a.Views7d); err != nil {
			_ = rows.Close()
			return fmt.Errorf("scan ai agent: %w", err)
		}
		st.AIAgents = append(st.AIAgents, a)
	}
	if err := closeRows(rows); err != nil {
		return fmt.Errorf("ai agents: %w", err)
	}

	if st.AILivePages, err = s.pathCounts(ctx,
		`SELECT path, COUNT(*) AS c FROM page_views
		  WHERE agent LIKE 'ai-live:%' AND viewed_at >= ?
		  GROUP BY path ORDER BY c DESC, path LIMIT 10`, cut30); err != nil {
		return fmt.Errorf("ai live pages: %w", err)
	}
	if st.AIReferrals, err = s.labelCounts(ctx,
		`SELECT CASE WHEN utm_source <> '' THEN 'utm_source=' || utm_source ELSE referrer_host END,
		        COUNT(*) AS c
		   FROM page_views
		  WHERE client_kind='human' AND viewed_at >= ?
		    AND (referrer_host IN `+aiReferrerHosts+` OR utm_source LIKE '%chatgpt%'
		         OR utm_source LIKE '%perplexity%' OR utm_source LIKE '%claude%'
		         OR utm_source LIKE '%copilot%' OR utm_source LIKE '%gemini%')
		  GROUP BY 1 ORDER BY c DESC LIMIT 10`, cut30); err != nil {
		return fmt.Errorf("ai referrals: %w", err)
	}
	if st.TopNetworks, err = s.labelCounts(ctx,
		`SELECT network || ' (' || client_kind || ')', COUNT(*) AS c FROM page_views
		  WHERE network <> '' AND viewed_at >= ?
		  GROUP BY network, client_kind ORDER BY c DESC LIMIT 10`, cut30); err != nil {
		return fmt.Errorf("top networks: %w", err)
	}
	return nil
}

func (s *store) pathCounts(ctx context.Context, q, since string) ([]PathCount, error) {
	rows, err := s.db.QueryContext(ctx, q, since)
	if err != nil {
		return nil, err
	}
	var out []PathCount
	for rows.Next() {
		var pc PathCount
		if err := rows.Scan(&pc.Path, &pc.Count); err != nil {
			_ = rows.Close()
			return nil, err
		}
		out = append(out, pc)
	}
	return out, closeRows(rows)
}

func (s *store) labelCounts(ctx context.Context, q, since string) ([]LabelCount, error) {
	rows, err := s.db.QueryContext(ctx, q, since)
	if err != nil {
		return nil, err
	}
	var out []LabelCount
	for rows.Next() {
		var lc LabelCount
		if err := rows.Scan(&lc.Label, &lc.Count); err != nil {
			_ = rows.Close()
			return nil, err
		}
		out = append(out, lc)
	}
	return out, closeRows(rows)
}

// closeRows reports an iteration error, then closes.
func closeRows(rows interface {
	Err() error
	Close() error
}) error {
	if err := rows.Err(); err != nil {
		_ = rows.Close()
		return err
	}
	return rows.Close()
}

func (s *store) topPaths(ctx context.Context, since string) ([]PathCount, error) {
	rows, err := s.db.QueryContext(
		ctx,
		`SELECT path, COUNT(*) AS c FROM page_views
		  WHERE client_kind='human' AND viewed_at >= ?
		  GROUP BY path ORDER BY c DESC, path LIMIT 10`,
		since,
	)
	if err != nil {
		return nil, fmt.Errorf("top paths: %w", err)
	}
	defer func() { _ = rows.Close() }()
	var out []PathCount
	for rows.Next() {
		var pc PathCount
		if err := rows.Scan(&pc.Path, &pc.Count); err != nil {
			return nil, fmt.Errorf("scan top path: %w", err)
		}
		out = append(out, pc)
	}
	return out, rows.Err()
}

// topCompanies ranks the most-viewed company pages, resolving each CIK (parsed from
// the "/companies/{cik}" path) to a name/ticker via the cik_tickers mirror. This is
// the demand-per-name signal: which companies visitors actually look at.
func (s *store) topCompanies(ctx context.Context, since string) ([]CompanyViewCount, error) {
	rows, err := s.db.QueryContext(
		ctx,
		`SELECT substr(pv.path, 12) AS cik,
		        COALESCE(ct.company_name, ''), COALESCE(ct.ticker, ''),
		        COUNT(*) AS c
		   FROM page_views pv
		   LEFT JOIN cik_tickers ct ON ct.cik = substr(pv.path, 12)
		  WHERE pv.client_kind='human' AND pv.viewed_at >= ? AND pv.path LIKE '/companies/%'
		  GROUP BY cik ORDER BY c DESC, cik LIMIT 10`,
		since,
	)
	if err != nil {
		return nil, fmt.Errorf("top companies: %w", err)
	}
	defer func() { _ = rows.Close() }()
	var out []CompanyViewCount
	for rows.Next() {
		var c CompanyViewCount
		if err := rows.Scan(&c.CIK, &c.CompanyName, &c.Ticker, &c.Count); err != nil {
			return nil, fmt.Errorf("scan top company: %w", err)
		}
		out = append(out, c)
	}
	return out, rows.Err()
}
