// Named bots, so the traffic log can tell what kind of machine is reading. The question
// it answers is whether AI assistants are using the site: an assistant's *live* fetcher
// (ChatGPT-User, Perplexity-User, Claude-User) requests a page because a person just asked
// it something, which is the closest observable sign that the content is being served in
// an answer. Indexing and training crawlers are recorded separately: being in an index is
// not the same as being used.
//
// Matching is by User-Agent token, case-insensitive. A UA is self-reported, so this is a
// classification of what a client says it is, like the rest of the visit log. Some live
// fetchers present a browser-like UA with "compatible; Perplexity-User/1.0", without the
// word "bot", so before this table they were counted as human visitors.

package server

import "strings"

// Agent purposes, the prefix of the stored agent label.
const (
	agentAILive     = "ai-live"     // fetched on a person's behalf, to answer a question
	agentAISearch   = "ai-search"   // builds an AI assistant's search index
	agentAITraining = "ai-training" // collects training data
	agentSearch     = "search"      // classic search-engine indexer
	agentSEO        = "seo"         // SEO / backlink crawler
	agentPreview    = "preview"     // link preview when a URL is shared
)

type namedAgent struct {
	token   string // lowercase substring of the User-Agent
	name    string // display name
	purpose string
}

// namedAgents is checked in order; put a more specific token before any it contains.
var namedAgents = []namedAgent{
	// Live, user-initiated fetches by AI assistants.
	{"chatgpt-user", "ChatGPT-User", agentAILive},
	{"perplexity-user", "Perplexity-User", agentAILive},
	{"claude-user", "Claude-User", agentAILive},
	{"mistralai-user", "MistralAI-User", agentAILive},
	{"duckassistbot", "DuckAssistBot", agentAILive},
	{"meta-externalfetcher", "Meta-ExternalFetcher", agentAILive},
	// AI assistants' search indexes.
	{"oai-searchbot", "OAI-SearchBot", agentAISearch},
	{"perplexitybot", "PerplexityBot", agentAISearch},
	{"claude-searchbot", "Claude-SearchBot", agentAISearch},
	{"youbot", "YouBot", agentAISearch},
	// Training-data collection.
	{"gptbot", "GPTBot", agentAITraining},
	{"claudebot", "ClaudeBot", agentAITraining},
	{"anthropic-ai", "anthropic-ai", agentAITraining},
	{"ccbot", "CCBot", agentAITraining},
	{"bytespider", "Bytespider", agentAITraining},
	{"meta-externalagent", "Meta-ExternalAgent", agentAITraining},
	{"amazonbot", "Amazonbot", agentAITraining},
	{"cohere-ai", "cohere-ai", agentAITraining},
	{"diffbot", "Diffbot", agentAITraining},
	// Classic search. Bing's index also feeds ChatGPT search and Copilot.
	{"googlebot", "Googlebot", agentSearch},
	{"bingbot", "Bingbot", agentSearch},
	{"applebot", "Applebot", agentSearch},
	{"duckduckbot", "DuckDuckBot", agentSearch},
	{"yandexbot", "YandexBot", agentSearch},
	{"baiduspider", "Baiduspider", agentSearch},
	// SEO tools.
	{"ahrefsbot", "AhrefsBot", agentSEO},
	{"semrushbot", "SemrushBot", agentSEO},
	{"mj12bot", "MJ12bot", agentSEO},
	{"dotbot", "DotBot", agentSEO},
	// Link previews.
	{"facebookexternalhit", "facebookexternalhit", agentPreview},
	{"twitterbot", "Twitterbot", agentPreview},
	{"linkedinbot", "LinkedInBot", agentPreview},
	{"slackbot", "Slackbot", agentPreview},
	{"discordbot", "Discordbot", agentPreview},
	{"telegrambot", "TelegramBot", agentPreview},
}

// identifyAgent returns the stored agent label ("<purpose>:<name>") for a known bot, or
// "" when the User-Agent names none of them.
func identifyAgent(ua string) string {
	u := strings.ToLower(ua)
	for _, a := range namedAgents {
		if strings.Contains(u, a.token) {
			return a.purpose + ":" + a.name
		}
	}
	return ""
}
