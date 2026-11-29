"""Second check on a "came true" claim: a skeptical verifier that sees the one claim on its own.

The realization judge searches every 8-K a company filed since its 10-K for one that shows a risk
landing, and a search tilts toward finding something: in an offline audit against labels two
people agreed on, about half of the claims that passed the quote and evidence gates were wrong,
and no rule on the signals the pipeline records (event type, wording, confidence) separated the
true ones from the false. The errors were judgment errors: a neighbouring topic read as the
factor's own, an orderly departure read as a retention failure, a deal closing read as the deal's
risk coming true.

The verifier is a different job: it is handed ONE claim (this factor, the one 8-K it cites, the
judge's quote and explanation) and asked whether the filing itself states harm from what this
factor warns about. A claim reaches the site only if it confirms. It can therefore only remove
cards, never add one. Measured offline on 31 labelled claims, it let through none of the 17 false
ones, on the half the prompt was written against and on the held-out half alike, and kept 7 of
the 14 true ones: the trade the operator chose, that a wrong card costs more than a missed one.

It runs on the strongest current model rather than the judge's: a check is worth most when its
mistakes are not the judge's own, and it sees only the handful of claims a run produces, so the
cost is small. That model takes neither a temperature nor a forced tool call, so the tool is
offered with automatic choice and a strict schema, and the prompt names it.
"""

from __future__ import annotations

import hashlib
from typing import Any, Literal

from langchain_anthropic import ChatAnthropic
from langchain_core.messages import HumanMessage, SystemMessage
from pydantic import BaseModel, Field

from filings_orchestrator.change_detection.realization import RealizationEvent
from filings_orchestrator.cost import emit_llm_call

DEFAULT_VERIFIER_MODEL = "claude-opus-5-5"
# How much of the risk factor the verifier reads. The judge reads the factor's opening (it scans
# many events at once, so its turn is kept short); the verifier reads one claim, so it is shown
# enough of the factor to tell its core subject from a facet the opening happens to mention.
VERIFIER_RISK_TEXT_CHARS = 4000
VERIFIER_EFFORT: Literal["high"] = "high"

_SYSTEM_PROMPT = (
    "You check one claim made by another reviewer. The claim is that a risk a company warned "
    "about in its 10-K has since COME TRUE, as shown by ONE later 8-K. You see the risk factor, "
    "the 8-K (with its press release where it has one), and the passage the reviewer quoted. "
    "Your job is to catch claims that should not be published. A wrong 'came true' card costs "
    "far more than a missed one, so confirm only what the filing itself establishes.\n\n"
    "Confirm the claim only if ALL of these hold:\n"
    "1. The 8-K states that a HARM has befallen the company: an adverse outcome that has "
    "happened, or a concrete adverse step toward the very harm the factor warns about (a notice "
    "received, a charge taken, a deal or approval that failed or was delayed, a person who "
    "left under the circumstances the factor fears).\n"
    "2. The harm is the one THIS factor warns about: its core subject, not a neighbouring topic "
    "or a facet it mentions in passing.\n"
    "3. The connection is made by the filing, in words. A decline in results, a cost, or a "
    "charge counts only if the filing itself attributes it to what this factor names; a number "
    "that merely moved does not.\n\n"
    "Do NOT confirm when the event is the company taking on the exposure rather than suffering "
    "the harm (completing an acquisition, issuing debt or equity, signing an agreement, "
    "appointing someone), when it is a routine or orderly event the filing presents as such, or "
    "when confirming would require you to infer a link the filing does not state. When in "
    "doubt, do not confirm.\n\n"
    "Call submit_check exactly once."
)


class VerifierCheck(BaseModel):
    """The verifier's answer on one claim."""

    reasoning: str = Field(
        description=(
            "Two or three sentences: what harm the 8-K states, if any, and whether the filing "
            "ties it to this factor's core subject in words."
        )
    )
    confirmed: bool = Field(description="True only if the claim should be published.")


_TOOL = {
    "name": "submit_check",
    "description": "Submit whether the claim should be published. Call exactly once.",
    "strict": True,
    "input_schema": {
        "type": "object",
        "additionalProperties": False,
        "required": ["reasoning", "confirmed"],
        "properties": {
            "reasoning": {
                "type": "string",
                "description": VerifierCheck.model_fields["reasoning"].description,
            },
            "confirmed": {"type": "boolean"},
        },
    },
}


def verifier_fingerprint() -> str:
    """Hash of everything that decides what the verifier reads and how hard it thinks. A
    change to any of it re-derives every verdict, exactly as a change to the judge does."""
    material = "\x00".join(
        (_SYSTEM_PROMPT, repr(_TOOL), str(VERIFIER_RISK_TEXT_CHARS), VERIFIER_EFFORT, _layout())
    )
    return hashlib.sha256(material.encode("utf-8")).hexdigest()[:8]


def verifier_tag(model_name: str = DEFAULT_VERIFIER_MODEL) -> str:
    """The verifier's part of the realization version: its model and fingerprint."""
    return f"verify-{model_name}-{verifier_fingerprint()}"


def _layout() -> str:
    return build_verifier_prompt(
        risk_text="{risk}",
        company="{company}",
        event=RealizationEvent("{date}", "{type}", "{item}", "{summary}", "{text}"),
        quote="{quote}",
        evidence="{evidence}",
    )


def build_realization_verifier(model_name: str = DEFAULT_VERIFIER_MODEL) -> Any:
    """The verifier model bound to its tool. Thinking is adaptive and set by effort; the model
    accepts no temperature and no forced tool choice."""
    model = ChatAnthropic(
        model_name=model_name,
        timeout=180,
        stop=None,
        max_tokens_to_sample=16000,
        effort=VERIFIER_EFFORT,
    )
    return model.bind_tools([_TOOL], tool_choice="auto")


def build_verifier_prompt(
    *, risk_text: str, company: str, event: RealizationEvent, quote: str, evidence: str
) -> str:
    return (
        f"RISK FACTOR (from {company}'s 10-K):\n{risk_text}\n\n"
        f"8-K filed {event.filing_date}, Item {event.item or '-'}, classified {event.event_type}:\n"
        f"Summary: {event.summary}\n\n"
        f"Disclosure text, with any press release:\n"
        f"{event.source_text.strip() or event.summary}\n\n"
        f"THE CLAIM\nQuoted passage: {quote}\n"
        f"Reviewer's explanation: {evidence}"
    )


def verify_realization(
    model: Any,
    *,
    risk_text: str,
    company: str,
    event: RealizationEvent,
    quote: str,
    evidence: str,
    model_name: str,
    accession_number: str | None = None,
) -> VerifierCheck:
    """Ask the verifier whether one claim should be published. Records the call for cost
    accounting; raises when no usable answer comes back, so the risk is retried next run rather
    than stored unchecked."""
    prompt = build_verifier_prompt(
        risk_text=risk_text, company=company, event=event, quote=quote, evidence=evidence
    )
    response = model.invoke([SystemMessage(content=_SYSTEM_PROMPT), HumanMessage(content=prompt)])
    emit_llm_call(
        model=model_name,
        stage="realization_verify",
        response=response,
        accession_number=accession_number,
    )
    for call in getattr(response, "tool_calls", None) or []:
        if call.get("name") == "submit_check":
            return VerifierCheck.model_validate(call["args"])
    raise RuntimeError("verifier did not call submit_check; cannot extract its check")
