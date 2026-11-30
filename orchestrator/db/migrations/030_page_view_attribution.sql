-- 030: page_views attribution, so the traffic log can answer who is reading, not only how
-- much.
--
--   agent       the named bot, as "<purpose>:<name>" (ai-live:ChatGPT-User,
--               ai-search:OAI-SearchBot, ai-training:GPTBot, search:Googlebot, ...); empty for
--               a browser or an unrecognised client. "ai-live" agents fetch a page because a
--               person just asked an assistant a question: the closest signal we can get that
--               the content is being served in an answer.
--   utm_source  the utm_source query parameter when present (ChatGPT tags the links it cites
--               utm_source=chatgpt.com), so citation click-throughs are counted even when the
--               Referer is stripped.
--   network     for NON-HUMAN requests only: the hosting provider when known and the /24
--               (IPv4) or /48 (IPv6) network, so one operator harvesting the site from many
--               addresses shows up as one source. Never recorded for a human visit, which
--               keeps the log's privacy design: no IP-derived data about people.

ALTER TABLE page_views ADD COLUMN agent TEXT NOT NULL DEFAULT '';
ALTER TABLE page_views ADD COLUMN utm_source TEXT NOT NULL DEFAULT '';
ALTER TABLE page_views ADD COLUMN network TEXT NOT NULL DEFAULT '';
