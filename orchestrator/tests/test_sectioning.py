"""Tests for risk-factor section segmentation (ADR 0042; robustness fix).

Hermetic and offline — inline synthetic 10-K HTML exercises the real structural cases:
the table-of-contents vs the real section, the several ways filers title the heading
("Item 1A. Risk Factors", "Item 1A—Risk Factors", plain "Risk Factors"), a non-bold
heading (the fallback path), bold-header splitting, an inline bold word that must not
over-segment, the Item 1B boundary, the Item-1 cross-reference over-capture guard, and
the degenerate-parse floor. Fixtures are sized past that floor so a real section clears
it while a table-of-contents entry does not.
"""

from __future__ import annotations

from filings_orchestrator.change_detection.sectioning import (
    RiskFactorBlock,
    _block_hash,
    _normalize_ws,
    segment_risk_factors,
)

# A long body so each risk factor — and the section as a whole — clears the
# degenerate-parse floor, as a real section does and a TOC entry does not.
_BODY = (
    "A significant portion of our results depends on this factor, and adverse "
    "developments could materially and adversely affect our business, financial "
    "condition, results of operations, cash flows, and prospects in ways that are "
    "difficult to predict, outside our control, and potentially prolonged. We may be "
    "unable to mitigate these effects through pricing, cost control, or other measures. "
)

_FACTORS = [
    (
        "Our revenue is concentrated among a small number of large customers, and the "
        "loss of any of them would harm our operating results.",
        "A significant portion of our revenue is derived from a few large customers. If "
        "we <b>lose</b> one of these customers, or if a customer reduces its purchases, "
        "our operating results would be materially and adversely affected. " + _BODY,
    ),
    (
        "We have a history of operating losses and may never achieve or sustain profitability.",
        "We have incurred operating losses in each fiscal year since our inception. " + _BODY,
    ),
    (
        "Substantial doubt may exist about our ability to continue as a going concern.",
        "Our recurring losses and negative cash flows raise substantial doubt about our "
        "ability to continue as a going concern within one year. " + _BODY,
    ),
]

_INTRO = (
    "The following risk factors could materially and adversely affect our business. You "
    "should carefully consider all of the risks described below before making an "
    "investment decision. " + _BODY
)

_TOC = (
    "<div><b>Item 1A.</b> Risk Factors .......... 12</div>"
    "<div><b>Item 1B.</b> Unresolved Staff Comments .......... 40</div>"
    "<div><b>Item 2.</b> Properties .......... 41</div>"
)
_TAIL = (
    '<div style="font-weight:bold">Item 1B. Unresolved Staff Comments</div><div>None.</div>'
    '<div style="font-weight:bold">Item 2. Properties</div>'
    "<div>Our corporate headquarters are in Delaware under a long-term lease.</div>"
)


def _factors_html(bold_factors: bool) -> str:
    weight = ' style="font-weight:700"' if bold_factors else ""
    parts = [f"<div>{_INTRO}</div>"]
    for heading, body in _FACTORS:
        parts.append(f"<div{weight}>{heading}</div><div>{body}</div>")
    return "".join(parts)


def _tenk(
    heading: str, *, bold_heading: bool = True, bold_factors: bool = True, before_section: str = ""
) -> str:
    """A synthetic 10-K: TOC, optional Item-1 prose, the Risk Factors heading (as given),
    three risk factors, and the Item 1B / Item 2 boundary."""
    hw = ' style="font-weight:bold"' if bold_heading else ""
    return (
        "<html><body>"
        + _TOC
        + before_section
        + f"<div{hw}>{heading}</div>"
        + _factors_html(bold_factors)
        + _TAIL
        + "</body></html>"
    )


def test_standard_item1a_heading_splits_intro_plus_one_per_factor() -> None:
    blocks = segment_risk_factors(_tenk("Item 1A. Risk Factors"))
    assert len(blocks) == 4  # intro + three bold-headed risk factors
    assert all(isinstance(b, RiskFactorBlock) for b in blocks)
    assert blocks[0].heading is None
    assert blocks[1].heading is not None and "revenue is concentrated" in blocks[1].heading.lower()
    assert blocks[3].heading is not None and "going concern" in blocks[3].heading.lower()


def test_heading_without_item_prefix() -> None:
    # Nike / McDonald's title the real heading just "Risk Factors" (Item 1A only in TOC).
    blocks = segment_risk_factors(_tenk("Risk Factors"))
    assert len(blocks) == 4
    assert "going concern" in " ".join(b.text.lower() for b in blocks)


def test_heading_item1a_em_dash() -> None:
    # Costco writes "Item 1A—Risk Factors" (em-dash separator).
    blocks = segment_risk_factors(_tenk("Item 1A—Risk Factors"))
    assert len(blocks) == 4
    assert "going concern" in " ".join(b.text.lower() for b in blocks)


def test_non_bold_heading_uses_fallback() -> None:
    # Intel / JPMorgan don't bold the heading; the specific-text fallback still locates it.
    blocks = segment_risk_factors(
        _tenk("Item 1A. Risk Factors", bold_heading=False, bold_factors=False)
    )
    assert len(blocks) >= 1
    assert all(b.heading is None for b in blocks)  # no bold headers -> size-merge fallback
    joined = " ".join(b.text.lower() for b in blocks)
    assert "going concern" in joined
    assert "none." not in joined  # boundary still excludes Item 1B


def test_going_concern_isolated_in_one_block() -> None:
    blocks = segment_risk_factors(_tenk("Item 1A. Risk Factors"))
    assert sum("going concern" in b.text.lower() for b in blocks) == 1


def test_picks_real_section_not_table_of_contents() -> None:
    blocks = segment_risk_factors(_tenk("Item 1A. Risk Factors"))
    assert any("carefully consider all of the risks" in b.text.lower() for b in blocks)


def test_boundary_excludes_later_items() -> None:
    blocks = segment_risk_factors(_tenk("Item 1A. Risk Factors"))
    joined = " ".join(b.text.lower() for b in blocks)
    assert "unresolved staff comments" not in joined
    assert "corporate headquarters" not in joined


def test_inline_bold_word_does_not_start_a_new_block() -> None:
    blocks = segment_risk_factors(_tenk("Item 1A. Risk Factors"))
    assert "lose one of these customers" in blocks[1].text.lower()


def test_item1_crossreference_does_not_leak_business() -> None:
    # A (non-bold) "Item 1A. Risk Factors" cross-reference inside a long Item-1 Business
    # section must not start the section and pull Business content in. The real bold
    # heading, which follows, is the true start.
    crossref = (
        "<div>See Item 1A. Risk Factors below for a discussion of the risks. "
        "BUSINESSMARKER our operating segments and products are described here. " + _BODY + "</div>"
    ) * 4
    blocks = segment_risk_factors(_tenk("Item 1A. Risk Factors", before_section=crossref))
    joined = " ".join(b.text.lower() for b in blocks)
    assert "businessmarker" not in joined
    assert "going concern" in joined


def test_degenerate_tiny_section_is_suppressed() -> None:
    # Only a TOC (Item 1A a line from Item 1B) and no real section -> empty, not a
    # misleading fragment.
    assert segment_risk_factors("<html><body>" + _TOC + "</body></html>") == []


def test_no_risk_factors_section_returns_empty() -> None:
    assert (
        segment_risk_factors("<html><body><p>No risk factors here at all.</p></body></html>") == []
    )


def test_blocks_have_sequential_index_and_stable_hash() -> None:
    blocks = segment_risk_factors(_tenk("Item 1A. Risk Factors"))
    for i, b in enumerate(blocks):
        assert b.index == i
        assert len(b.block_hash) == 64
        int(b.block_hash, 16)  # valid hex — raises if not


def test_hash_is_whitespace_invariant_but_content_sensitive() -> None:
    assert _normalize_ws("a  b\n c\t d") == "a b c d"
    assert _block_hash(_normalize_ws("Foo  bar")) == _block_hash(_normalize_ws("Foo bar"))
    assert _block_hash(_normalize_ws("Foo bar")) != _block_hash(_normalize_ws("Foo baz"))


# --- tier 3: modern inline-XBRL filings located via table-of-contents anchors ---
# Reproduces the Intel / Microsoft failure mode: a NON-bold Risk Factors heading laid out
# as a table row (item number and title in separate cells), with the title's word
# fragmented across tagged spans ("Ris" + "k" + " Factors") so the text tiers can't match
# it — but an auto-generated TOC of in-page anchor links whose targets bound the section.


def _inline_xbrl_tenk(*, fragment_heading: bool = True, with_end_anchor: bool = True) -> str:
    title = "Ris<span>k</span> Factors" if fragment_heading else "Risk Factors"
    end_link = (
        '<tr><td><a href="#usc">Unresolved Staff Comments</a></td><td>30</td></tr>'
        if with_end_anchor
        else ""
    )
    toc = (
        "<table>"
        '<tr><td><a href="#biz">Business</a></td><td>1</td></tr>'
        '<tr><td><a href="#rf">Risk Factors</a></td><td>14</td></tr>' + end_link + "</table>"
    )
    # Non-bold (font-weight:400) table-row heading — the tier-1/2 blind spot.
    heading = (
        '<div id="rf"><table><tr>'
        '<td><span style="font-weight:400">Item 1A.</span></td>'
        f'<td><span style="font-weight:400">{title}</span></td>'
        "</tr></table></div>"
    )
    end = (
        '<div id="usc"><div style="font-weight:bold">Item 1B. Unresolved Staff Comments</div>'
        "<div>None.</div></div>"
    )
    return (
        "<html><body>" + toc + heading + _factors_html(bold_factors=True) + end + "</body></html>"
    )


def test_inline_xbrl_located_via_toc_anchor() -> None:
    blocks = segment_risk_factors(_inline_xbrl_tenk())
    assert len(blocks) >= 3  # intro + bold-headed risk factors
    joined = " ".join(b.text.lower() for b in blocks)
    assert "going concern" in joined
    assert "unresolved staff comments" not in joined  # the end anchor bounds the section
    assert "none." not in joined


def test_inline_xbrl_fragmented_heading_still_locates() -> None:
    # The fragmented "Ris k Factors" heading is exactly what defeats the text tiers; the
    # TOC anchor locates the section regardless of how the heading text is broken up.
    frag = segment_risk_factors(_inline_xbrl_tenk(fragment_heading=True))
    assert any("going concern" in b.text.lower() for b in frag)


def test_inline_xbrl_without_end_anchor_degrades_to_empty() -> None:
    # No next-section TOC link to bound the end -> safe degrade to no blocks, never an
    # over-capture that swallows the rest of the document.
    assert segment_risk_factors(_inline_xbrl_tenk(with_end_anchor=False)) == []


def test_toc_anchor_tier_not_used_when_bold_heading_present() -> None:
    # A normal bold-heading filing must still be located by tier 1 even if it also carries
    # TOC anchors — the new tier only runs when the text tiers find nothing.
    bold = segment_risk_factors(_tenk("Item 1A. Risk Factors"))
    assert len(bold) == 4  # unchanged from the tier-1 standard case


# --- over-capture guard: inline-XBRL end markers undetected -> span runs too long ---


def _oversize_tenk(body_reps: int) -> str:
    body = "An adverse development could materially and adversely affect our business. " * body_reps
    return (
        "<html><body>"
        '<div style="font-weight:bold">Item 1A. Risk Factors</div>'
        f"<div>{body}</div>"
        '<div style="font-weight:bold">Item 1B. Unresolved Staff Comments</div><div>None.</div>'
        "</body></html>"
    )


def test_oversized_section_suppressed_as_over_capture() -> None:
    # ~550k chars between the located start and end -> an over-capture (the Morgan Stanley
    # case, where undetected Item 1B/1C/2 markers let the span run to Item 9A). Suppressed.
    assert segment_risk_factors(_oversize_tenk(7500)) == []


def test_large_section_under_cap_is_kept() -> None:
    # A genuinely large (but plausible) section stays -> the guard never over-suppresses.
    blocks = segment_risk_factors(_oversize_tenk(1500))  # ~110k chars
    total = sum(len(b.text) for b in blocks)
    assert blocks and 1500 < total < 400_000


# --- Italic factor headings under bold group headings -------------------------------------
#
# Many filers bold only the GROUP heading and italicise each factor's heading. Splitting on
# bold alone folds the whole group into one block; these cases pin the italic split and the
# structural check that keeps italics which are NOT factor headings from cutting a factor.


def _italic_section(groups: list[tuple[str, list[str]]], *, intro: str = _INTRO) -> str:
    """A Risk Factors section whose group headings are bold and whose factor headings are
    italic paragraphs (each followed by a body paragraph)."""
    parts = [f"<div>{intro}</div>"]
    for group, headings in groups:
        parts.append(f'<div style="font-weight:bold">{group}</div>')
        for heading in headings:
            parts.append(f"<p><i>{heading}</i></p><p>{_BODY} {_BODY}</p>")
    return (
        '<html><body><div style="font-weight:bold">Item 1A. Risk Factors</div>'
        + "".join(parts)
        + _TAIL
        + "</body></html>"
    )


_GROUPS = [
    (
        "Risks Related to Our Business",
        [
            "Our revenue is concentrated among a small number of large customers.",
            "We have a history of operating losses and may never achieve profitability.",
        ],
    ),
    (
        "Risks Related to Our Indebtedness",
        ["Our substantial indebtedness could adversely affect our financial condition."],
    ),
]


def test_italic_factor_headings_split_into_their_own_blocks() -> None:
    blocks = segment_risk_factors(_italic_section(_GROUPS))
    headings = [b.heading for b in blocks]
    for _, factor_headings in _GROUPS:
        for heading in factor_headings:
            assert heading in headings
    # One factor per block: the indebtedness factor does not carry the business factors.
    debt = next(b for b in blocks if b.heading and "indebtedness could" in b.heading)
    assert "operating losses" not in debt.text


def test_bold_only_structure_is_unchanged() -> None:
    # A filing that bolds every factor heading segments exactly as before: no italics, no
    # new cuts, identical blocks and hashes.
    html = _tenk("Item 1A. Risk Factors")
    blocks = segment_risk_factors(html)
    assert len(blocks) == 4
    assert [b.block_hash for b in blocks] == [_block_hash(b.text) for b in blocks]


def test_mid_paragraph_italics_do_not_split() -> None:
    # A defined term or cross-reference in italics inside a paragraph is not a heading.
    body = (
        "We rely on the <i>Master Services Agreement with our largest customer</i> for much "
        "of our revenue. " + _BODY
    )
    html = _italic_section(_GROUPS).replace(f"<p>{_BODY} {_BODY}</p>", f"<p>{body}</p>", 1)
    blocks = segment_risk_factors(html)
    assert not any(b.heading and "Master Services" in b.heading for b in blocks)


def test_italic_bullet_sub_items_do_not_split() -> None:
    # Italic sub-items of one factor (bullets, no capital start) stay inside that factor.
    bullets = "".join(
        f"<p><i>• the loss of a key customer contract in region {n}</i>; and</p><p>{_BODY}</p>"
        for n in range(3)
    )
    groups = [("Risks Related to Our Business", ["Our revenue is concentrated in few customers."])]
    html = _italic_section(groups).replace("</p>" + _TAIL, "</p>" + bullets + _TAIL)
    blocks = segment_risk_factors(html)
    assert not any(b.heading and b.heading.startswith("•") for b in blocks)


def test_italic_heading_after_unfinished_sentence_does_not_split() -> None:
    # A heading wrapped across lines: the italic "continuation" follows a sentence that has
    # not ended, so it is not a new factor.
    html = (
        '<html><body><div style="font-weight:bold">Item 1A. Risk Factors</div>'
        f"<div>{_INTRO}</div>"
        '<div style="font-weight:bold">Risks Related to Our Business</div>'
        f"<p><i>Our revenue is concentrated among a small number of customers.</i></p>"
        f"<p>{_BODY} and the outcome depends on</p>"
        f"<p><i>Developments That Remain Outside Our Control and Are Hard to Predict.</i></p>"
        f"<p>{_BODY} {_BODY}</p>" + _TAIL + "</body></html>"
    )
    blocks = segment_risk_factors(html)
    assert not any(b.heading and b.heading.startswith("Developments") for b in blocks)


def test_italic_intro_paragraph_stays_with_the_section_title() -> None:
    # An italic intro right after "Item 1A. Risk Factors" is not a factor; cutting there
    # would only detach the title and change the intro block's hash for no reason.
    intro = (
        "<i>Investing in our securities involves a high degree of risk. You should carefully "
        "consider the risks described below.</i> " + _BODY
    )
    blocks = segment_risk_factors(_italic_section(_GROUPS, intro=intro))
    assert blocks[0].heading is None
    assert blocks[0].text.startswith("Item 1A. Risk Factors")


def test_italic_heading_after_short_bold_sub_label_splits() -> None:
    # A short bold label ("Credit Risk") is under the bold-heading length floor, so it is
    # appended as text; the italic factor after it is still a boundary.
    groups = [
        ("Risks Related to Our Business", ["Weak economic conditions could harm our results."]),
    ]
    extra = (
        '<div style="font-weight:bold">Credit Risk</div>'
        "<p><i>Deteriorating credit quality could adversely impact the Company</i>.</p>"
        f"<p>{_BODY} {_BODY}</p>"
    )
    html = _italic_section(groups).replace(_TAIL, extra + _TAIL)
    blocks = segment_risk_factors(html)
    credit = [b for b in blocks if b.heading and b.heading.startswith("Deteriorating credit")]
    assert len(credit) == 1
    assert "Weak economic conditions" not in credit[0].text


def test_page_footer_between_factors_does_not_block_a_split() -> None:
    # "... affect us. 24 Acme Financial Corporation" is a running page footer, not an
    # unfinished sentence.
    html = _italic_section(_GROUPS).replace(
        f"{_BODY} {_BODY}</p><p><i>We have a history",
        f"{_BODY} {_BODY} 24 Acme Financial Corporation</p><p><i>We have a history",
    )
    assert "Acme Financial Corporation" in html
    blocks = segment_risk_factors(html)
    assert any(b.heading and b.heading.startswith("We have a history") for b in blocks)


def test_non_italic_apostrophe_does_not_cut_a_heading_short() -> None:
    # "...meet its customers" + "'" (not italic) + " growing needs." is one heading.
    groups = [("Risks Related to Our Business", ["Our revenue is concentrated in few customers."])]
    extra = (
        "<p><i>We may not be able to scale quickly enough to meet our customers</i>\u2019"
        "<i> growing needs.</i></p>"
        f"<p>{_BODY} {_BODY}</p>"
    )
    html = _italic_section(groups).replace(_TAIL, extra + _TAIL)
    blocks = segment_risk_factors(html)
    prefix = "We may not be able to scale"
    scaled = [b for b in blocks if b.heading and b.heading.startswith(prefix)]
    assert len(scaled) == 1
    assert scaled[0].heading is not None and scaled[0].heading.endswith("growing needs.")


# --- where the section ends -----------------------------------------------------------
#
# The section ends at the next item. A false end cuts it short, and the next year's 10-K
# then diffs almost every factor as newly added (Amgen's 2025 section kept only its summary).


def _section_with(inserted: str) -> str:
    """The standard synthetic 10-K with `inserted` placed after the first risk factor."""
    html = _tenk("Item 1A. Risk Factors")
    first_body_end = html.index("</div>", html.index(_FACTORS[0][1][:40])) + len("</div>")
    return html[:first_body_end] + inserted + html[first_body_end:]


def test_a_cross_reference_to_another_item_does_not_end_the_section() -> None:
    xref = (
        "<div>For details see Part I, Item 2. Management's Discussion and Analysis of "
        "Financial Condition in our quarterly report, and Item 1C. of this annual report. "
        + _BODY
        + "</div>"
    )
    blocks = segment_risk_factors(_section_with(xref))
    joined = " ".join(b.text.lower() for b in blocks)
    assert "going concern" in joined  # the last factor is still in the section
    assert "unresolved staff comments" not in joined


def test_a_risk_factor_titled_like_a_section_does_not_end_it() -> None:
    factor = (
        '<div style="font-weight:700">Legal proceedings, disputes and government inquiries '
        "could adversely affect our business and results of operations.</div>"
        f"<div>We are subject to claims and lawsuits in the ordinary course. {_BODY}</div>"
    )
    blocks = segment_risk_factors(_section_with(factor))
    headings = [b.heading or "" for b in blocks]
    assert any(h.startswith("Legal proceedings, disputes") for h in headings)
    assert "going concern" in " ".join(b.text.lower() for b in blocks)


def test_the_next_item_still_ends_the_section_across_a_zero_width_space() -> None:
    html = _tenk("Item 1A. Risk Factors").replace(
        "Item 1B. Unresolved Staff Comments", "Item 1B.​ Unresolved Staff Comments"
    )
    joined = " ".join(b.text.lower() for b in segment_risk_factors(html))
    assert "going concern" in joined
    assert "none." not in joined and "corporate headquarters" not in joined
