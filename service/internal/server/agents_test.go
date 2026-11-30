package server

import "testing"

func TestIdentifyAgent(t *testing.T) {
	cases := []struct {
		ua, want string
	}{
		// Live fetches on a person's behalf, including the browser-like UAs without "bot".
		{"Mozilla/5.0 AppleWebKit/537.36 (KHTML, like Gecko); compatible; ChatGPT-User/1.0; +https://openai.com/bot", "ai-live:ChatGPT-User"},
		{"Mozilla/5.0 AppleWebKit/537.36 (KHTML, like Gecko; compatible; Perplexity-User/1.0; +https://perplexity.ai/perplexity-user)", "ai-live:Perplexity-User"},
		{"Mozilla/5.0 AppleWebKit/537.36 (KHTML, like Gecko; compatible; Claude-User/1.0; +Claude-User@anthropic.com)", "ai-live:Claude-User"},
		// Indexers and training crawlers are told apart from the live fetchers.
		{"Mozilla/5.0 AppleWebKit/537.36 (KHTML, like Gecko); compatible; OAI-SearchBot/1.0; +https://openai.com/searchbot", "ai-search:OAI-SearchBot"},
		{"Mozilla/5.0 AppleWebKit/537.36 (KHTML, like Gecko; compatible; PerplexityBot/1.0; +https://perplexity.ai/perplexitybot)", "ai-search:PerplexityBot"},
		{"Mozilla/5.0 AppleWebKit/537.36 (KHTML, like Gecko; compatible; GPTBot/1.1; +https://openai.com/gptbot)", "ai-training:GPTBot"},
		{"Mozilla/5.0 AppleWebKit/537.36 (KHTML, like Gecko; compatible; ClaudeBot/1.0; +claudebot@anthropic.com)", "ai-training:ClaudeBot"},
		{"Mozilla/5.0 (compatible; Googlebot/2.1; +http://www.google.com/bot.html)", "search:Googlebot"},
		{"Mozilla/5.0 (compatible; bingbot/2.0; +http://www.bing.com/bingbot.htm)", "search:Bingbot"},
		{"facebookexternalhit/1.1", "preview:facebookexternalhit"},
		// A browser, and an unrecognised client, are not named.
		{"Mozilla/5.0 (Macintosh; Intel Mac OS X 14_0) AppleWebKit/537.36 Chrome/120 Safari/537.36", ""},
		{"curl/8.4.0", ""},
	}
	for _, c := range cases {
		if got := identifyAgent(c.ua); got != c.want {
			t.Errorf("identifyAgent(%q) = %q, want %q", c.ua, got, c.want)
		}
	}
}

func TestLiveAIFetcherIsNotCountedAsHuman(t *testing.T) {
	ua := "Mozilla/5.0 AppleWebKit/537.36 (KHTML, like Gecko; compatible; Perplexity-User/1.0; +https://perplexity.ai/perplexity-user)"
	if got := classifyClient(ua, "203.0.113.7"); got != clientCrawler {
		t.Errorf("classifyClient(Perplexity-User) = %q, want crawler", got)
	}
}

func TestNetworkLabel(t *testing.T) {
	cases := []struct {
		ip, want string
	}{
		{"47.76.12.34", "Alibaba Cloud 47.76.12.0/24"},
		{"203.0.113.7", "203.0.113.0/24"},
		{"2001:db8:abcd:12::1", "2001:db8:abcd::/48"},
		{"not-an-ip", ""},
	}
	for _, c := range cases {
		if got := networkLabel(c.ip); got != c.want {
			t.Errorf("networkLabel(%q) = %q, want %q", c.ip, got, c.want)
		}
	}
	if !isDatacenterIP("47.76.12.34") || isDatacenterIP("203.0.113.7") {
		t.Error("isDatacenterIP should still follow the provider ranges")
	}
}

func TestUTMSource(t *testing.T) {
	cases := map[string]string{
		"chatgpt.com":         "chatgpt.com",
		" ChatGPT.com ":       "chatgpt.com",
		"perplexity":          "perplexity",
		"<script>":            "",
		"a b":                 "",
		"":                    "",
		"x-very_long.source1": "x-very_long.source1",
	}
	for in, want := range cases {
		if got := utmSource(in); got != want {
			t.Errorf("utmSource(%q) = %q, want %q", in, got, want)
		}
	}
}
