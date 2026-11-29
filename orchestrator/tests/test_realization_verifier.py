"""The verifier: a second, skeptical check on each claim that clears the judge's gates."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
from sqlalchemy import Engine, text

from filings_orchestrator.change_detection import (
    VERIFIER_RISK_TEXT_CHARS,
    RealizationEvent,
    RealizationVerdict,
    realization_version,
    verifier_tag,
    verify_realization,
)
from filings_orchestrator.change_detection.verification import build_verifier_prompt
from filings_orchestrator.cli.track_realizations import realization_pass
from filings_orchestrator.persistence import apply_migrations, open_engine
from filings_orchestrator.persistence.repository import select_risks_needing_realization

from .test_realization import (  # the shared seed helpers and fakes
    _JV,
    _KDP_DISCLOSURE,
    _RV,
    MIGRATIONS_DIR,
    _FakeRealModel,
    _seed_8k,
    _seed_risk,
)


@pytest.fixture
def engine(tmp_path: Path) -> Engine:
    eng = open_engine(str(tmp_path / "filings.db"))
    apply_migrations(eng, migrations_dir=MIGRATIONS_DIR)
    return eng


_QUOTE = "has informed the Company of his intention to depart"
_GROUNDED = RealizationVerdict(
    is_realized=True,
    event_index=1,
    quote=_QUOTE,
    evidence="The departure of the head of the Coffee Operating Unit realizes the risk.",
    confidence=0.9,
)


class _Response:
    def __init__(self, tool_calls: list[dict[str, Any]]) -> None:
        self.tool_calls = tool_calls
        self.usage_metadata: dict[str, Any] = {}


class _FakeVerifier:
    def __init__(self, *, confirmed: bool | None, reasoning: str = "The filing says so.") -> None:
        self.confirmed = confirmed
        self.reasoning = reasoning
        self.prompts: list[str] = []

    def invoke(self, messages: list[Any]) -> _Response:
        self.prompts.append(messages[-1].content)
        if self.confirmed is None:
            return _Response([])  # answered in prose, never called the tool
        args = {"reasoning": self.reasoning, "confirmed": self.confirmed}
        return _Response([{"name": "submit_check", "args": args, "id": "t"}])


def _seed(
    engine: Engine, risk_text: str = "Losing key personnel could harm the integration."
) -> None:
    _seed_risk(
        engine,
        acc="tenk",
        cik="C",
        filed_at="2026-02-01",
        explanation="Retention risk.",
        risk_text=risk_text,
    )
    _seed_8k(engine, acc="e1", cik="C", filing_date="2026-05-01", summary=_KDP_DISCLOSURE)


def _run(engine: Engine, verdict: RealizationVerdict, verifier: Any) -> dict[str, int]:
    return realization_pass(
        engine,
        _FakeRealModel(verdict),
        model_name="m",
        judge_ver=_JV,
        realization_ver=_RV,
        limit=10,
        verifier=verifier,
        verifier_model_name="v",
    )


def _row(engine: Engine) -> tuple[Any, ...]:
    with engine.begin() as c:
        return tuple(
            c.execute(
                text(
                    "SELECT is_realized, rejected_by, rejected_detail, quote, realizing_accession "
                    "FROM risk_realizations"
                )
            ).one()
        )


def test_a_confirmed_claim_is_published(engine: Engine) -> None:
    _seed(engine)
    counts = _run(engine, _GROUNDED, _FakeVerifier(confirmed=True))
    assert counts["realized"] == 1 and counts["verifier_rejected"] == 0
    assert _row(engine) == (1, None, "", _QUOTE, "e1")


def test_a_declined_claim_is_kept_but_never_shown(engine: Engine) -> None:
    # Same contract as the gates: the refused claim and the reason are stored for diagnosis,
    # and is_realized stays 0, so the page shows nothing.
    _seed(engine)
    verifier = _FakeVerifier(confirmed=False, reasoning="An orderly departure, not a harm.")
    counts = _run(engine, _GROUNDED, verifier)
    assert counts["realized"] == 0 and counts["verifier_rejected"] == 1
    assert _row(engine) == (0, "verifier", "An orderly departure, not a harm.", _QUOTE, "e1")


def test_a_verifier_without_an_answer_leaves_the_risk_for_the_next_run(engine: Engine) -> None:
    # Never stored unchecked: no row means the selection picks the risk up again.
    _seed(engine)
    counts = _run(engine, _GROUNDED, _FakeVerifier(confirmed=None))
    assert counts["failed"] == 1 and counts["realized"] == 0
    with engine.begin() as c:
        assert c.execute(text("SELECT COUNT(*) FROM risk_realizations")).scalar_one() == 0


def test_the_verifier_is_not_asked_about_a_claim_a_gate_refused(engine: Engine) -> None:
    _seed(engine)
    verifier = _FakeVerifier(confirmed=True)
    invented = _GROUNDED.model_copy(update={"quote": "a quote that is nowhere in the filing"})
    counts = _run(engine, invented, verifier)
    assert counts["quote_rejected"] == 1 and verifier.prompts == []


def test_the_verifier_is_not_asked_when_the_judge_found_nothing(engine: Engine) -> None:
    _seed(engine)
    verifier = _FakeVerifier(confirmed=True)
    nothing = RealizationVerdict(is_realized=False, event_index=None, confidence=0.1)
    _run(engine, nothing, verifier)
    assert verifier.prompts == []


def test_the_verifier_reads_the_longer_factor_and_the_cited_filing(engine: Engine) -> None:
    # The judge reads the factor's opening; the verifier, seeing one claim, reads enough of it to
    # tell its core subject from a facet the opening mentions.
    long_factor = "Losing key personnel could harm the integration. " + "x" * 3000 + " TAIL"
    _seed(engine, risk_text=long_factor)
    verifier = _FakeVerifier(confirmed=True)
    _run(engine, _GROUNDED, verifier)
    (prompt,) = verifier.prompts
    assert "TAIL" in prompt, "the verifier must see past the judge's 900 characters"
    assert _KDP_DISCLOSURE in prompt and _QUOTE in prompt


def test_selection_carries_the_longer_factor_text(engine: Engine) -> None:
    _seed(engine, risk_text="y" * (VERIFIER_RISK_TEXT_CHARS + 500))
    (risk,) = select_risks_needing_realization(
        engine, judge_version=_JV, realization_version=_RV, limit=10
    )
    assert len(risk.risk_text) < len(risk.risk_text_long) == VERIFIER_RISK_TEXT_CHARS


def test_verify_realization_raises_without_the_tool_call() -> None:
    event = RealizationEvent("2026-05-01", "exec_departure", "5.02", "s", "text")
    try:
        verify_realization(
            _FakeVerifier(confirmed=None),
            risk_text="r",
            company="ACME",
            event=event,
            quote="q",
            evidence="e",
            model_name="v",
        )
    except RuntimeError:
        return
    raise AssertionError("a missing tool call must raise, so the risk is retried")


def test_the_verifier_is_part_of_the_version() -> None:
    # Changing what decides which claims are shown must re-derive the stored verdicts.
    plain = realization_version("m")
    vetted = realization_version("m", verifier=verifier_tag())
    assert vetted.startswith(plain + "+verify-") and vetted != plain
    assert verifier_tag() == verifier_tag()
    assert verifier_tag("other-model") != verifier_tag()


def test_prompt_falls_back_to_the_summary_without_disclosure_text() -> None:
    event = RealizationEvent("2026-05-01", "exec_departure", "5.02", "The summary.", "")
    prompt = build_verifier_prompt(
        risk_text="r", company="ACME", event=event, quote="q", evidence="e"
    )
    assert "Disclosure text, with any press release:\nThe summary." in prompt
