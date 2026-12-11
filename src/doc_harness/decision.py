"""Jev decision layer (TypeSafe System One via OpenRouter's Decisions API).

Jev answers bounded questions (yes/no, choice, score) with probabilities.
All thresholds and fallbacks live here, in plain code. If Jev is disabled or
unreachable, callers fall back to simple deterministic behaviour.
"""
import json
import os
import re
import urllib.error
import urllib.request
from dataclasses import dataclass, field
from datetime import datetime, timezone

from doc_harness.config import WORKSPACE_DIR

JEV_URL = "https://openrouter.ai/api/alpha/decisions"


class JevUnavailable(Exception):
    pass


def _env_float(name: str, default: float) -> float:
    try:
        return float(os.getenv(name, default))
    except ValueError:
        return default


def jev_enabled() -> bool:
    return os.getenv("JEV_ENABLED", "true").lower() not in {"0", "false", "no"} and bool(
        os.getenv("OPENROUTER_API_KEY")
    )


def jev_model() -> str:
    return os.getenv("JEV_MODEL", "typesafe/jev-1.14")


def _log(purpose: str, state_keys: list[str], answers: dict, cost) -> None:
    try:
        path = WORKSPACE_DIR / "research" / "jev_log.jsonl"
        path.parent.mkdir(parents=True, exist_ok=True)
        entry = {
            "time": datetime.now(timezone.utc).isoformat(timespec="seconds"),
            "purpose": purpose,
            "model": jev_model(),
            "state_keys": state_keys,
            "answers": answers,
            "cost_usd": cost,
        }
        with path.open("a", encoding="utf-8") as f:
            f.write(json.dumps(entry) + "\n")
    except Exception:
        pass


def decide(purpose: str, state: dict, questions: dict, timeout: int = 60) -> dict:
    """Call Jev. Returns the `answers` dict, or raises JevUnavailable."""
    if not jev_enabled():
        raise JevUnavailable("Jev is disabled or OPENROUTER_API_KEY is missing")
    payload = json.dumps({"model": jev_model(), "state": state, "questions": questions}).encode()
    req = urllib.request.Request(
        JEV_URL,
        data=payload,
        headers={
            "Authorization": f"Bearer {os.environ['OPENROUTER_API_KEY']}",
            "Content-Type": "application/json",
        },
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            body = json.load(resp)
    except urllib.error.HTTPError as exc:
        detail = exc.read().decode("utf-8", "replace")[:300]
        raise JevUnavailable(f"HTTP {exc.code}: {detail}") from exc
    except Exception as exc:
        raise JevUnavailable(str(exc)) from exc
    answers = body.get("answers")
    if not isinstance(answers, dict):
        raise JevUnavailable(f"Unexpected response: {str(body)[:200]}")
    _log(purpose, list(state), answers, (body.get("usage") or {}).get("cost"))
    return answers


def _noul(instructions: str, yes: str, no: str) -> dict:
    return {"type": "noul", "instructions": instructions, "criteria": {"true": yes, "false": no}}


# ------------------------------------------------------------ source filtering
def filter_sources(topic: str, draft_text: str, sources: list[dict]) -> list[dict]:
    """Keep sources Jev judges relevant to the draft. Raises JevUnavailable on failure."""
    threshold = _env_float("JEV_SOURCE_MIN", 0.6)
    scored: list[tuple[float, dict]] = []
    draft = draft_text[:12000]
    for start in range(0, len(sources), 10):
        batch = sources[start:start + 10]
        state = {"topic": topic, "draft_text": draft}
        questions = {}
        for i, src in enumerate(batch):
            state[f"source_{i}_title"] = src.get("title", "")
            state[f"source_{i}_snippet"] = src.get("snippet") or src.get("title", "")
            questions[f"source_{i}"] = _noul(
                f"Does `source_{i}_snippet` (from the page titled in `source_{i}_title`) contain facts, "
                f"definitions or examples that support the guide described by `topic` and `draft_text`?",
                "The source gives information that is on topic and reflected in the draft.",
                "The source is off topic, only loosely related, or not reflected in the draft.",
            )
        answers = decide("source_filter", state, questions)
        for i, src in enumerate(batch):
            p = float(answers.get(f"source_{i}", {}).get("noul", 0.0))
            scored.append((p, {**src, "relevance": round(p, 2)}))
    kept = [s for p, s in scored if p >= threshold]
    if not kept and scored:  # never return an empty reference list
        kept = [s for _, s in sorted(scored, key=lambda x: -x[0])[:3]]
    return kept


# ----------------------------------------------------------------- draft gate
def requested_pages(requirements: str) -> tuple[float, float] | None:
    m = re.search(r"(\d+)\s*(?:to|-|–|and)\s*(\d+)\s*pages?", requirements, re.I)
    if m:
        return float(m.group(1)), float(m.group(2))
    m = re.search(r"(\d+)\s*pages?", requirements, re.I)
    if m:
        n = float(m.group(1))
        return n, n
    return None


def estimate_pages(markdown: str) -> float:
    words = code_lines = images = 0
    in_code = False
    for line in markdown.splitlines():
        if line.strip().startswith("```"):
            in_code = not in_code
        elif in_code:
            code_lines += 1
        elif line.strip().startswith("!["):
            images += 1
        else:
            words += len(line.split())
    return words / 450 + code_lines / 45 + images * 0.4


@dataclass
class GateResult:
    passed: bool = True
    skipped: bool = False
    issues: list[str] = field(default_factory=list)
    details: list[str] = field(default_factory=list)

    def summary(self) -> str:
        head = "SKIPPED" if self.skipped else ("PASSED" if self.passed else "FAILED")
        return "\n".join([f"Jev draft quality gate: {head}"] + [f"  - {d}" for d in self.details])

    def feedback(self) -> str:
        return (
            "The automatic quality gate rejected draft.md. Fix these issues, rewrite draft.md, "
            "and call render_final_documents again:\n- " + "\n- ".join(self.issues)
        )


def evaluate_draft(requirements: str, draft_text: str, notes_text: str = "") -> GateResult:
    result = GateResult()

    # 1) Length: counted in code (a decision model cannot count words reliably)
    pages = requested_pages(requirements)
    est = estimate_pages(draft_text)
    if pages:
        lo, hi = pages
        result.details.append(f"length ~{est:.1f} pages (requested {lo:g}-{hi:g})")
        if est > hi + 1:
            result.issues.append(f"Too long: about {est:.1f} pages but at most {hi:g} were requested. Cut or shorten sections.")
        elif est < max(lo - 1, 0.5):
            result.issues.append(f"Too short: about {est:.1f} pages but at least {lo:g} were requested. Add useful detail.")
    else:
        result.details.append(f"length ~{est:.1f} pages (no page limit requested)")

    # 2) Jev judgments (call 1: draft only)
    plain_min = _env_float("JEV_PLAIN_MIN", 1.6)
    topic_min = _env_float("JEV_ON_TOPIC_MIN", 0.7)
    complete_min = _env_float("JEV_COMPLETE_MIN", 0.7)
    claims_min = _env_float("JEV_CLAIMS_MIN", 0.6)
    try:
        a = decide(
            "draft_gate",
            {"requirements": requirements, "draft": draft_text[:24000]},
            {
                "plain_english": {
                    "type": "score",
                    "instructions": "How plain and beginner-friendly is the language of `draft`, given what `requirements` asks for?",
                    "criteria": [
                        "Very technical and full of jargon",
                        "Somewhat technical",
                        "Mostly plain English",
                        "Very plain and beginner friendly",
                    ],
                },
                "on_topic": _noul(
                    "Does `draft` cover the subject and the questions that `requirements` asks for?",
                    "The draft covers what was requested.",
                    "The draft misses or ignores important parts of the request.",
                ),
                "complete": _noul(
                    "Is `draft` a finished document with an introduction, body sections and a summary, and no placeholder or TODO text?",
                    "The draft is complete.",
                    "The draft is unfinished, cut off, or contains placeholders.",
                ),
            },
        )
        plain = float(a["plain_english"]["score"])
        on_topic = float(a["on_topic"]["noul"])
        complete = float(a["complete"]["noul"])
        result.details.append(f"plain English {plain:.2f}/3 (min {plain_min})")
        result.details.append(f"on topic p={on_topic:.2f} (min {topic_min})")
        result.details.append(f"complete p={complete:.2f} (min {complete_min})")
        if plain < plain_min:
            result.issues.append("Language is too technical for the requested audience: use shorter sentences, everyday words, and explain jargon.")
        if on_topic < topic_min:
            result.issues.append("The draft does not fully cover what the user asked for: re-read the request and add the missing parts.")
        if complete < complete_min:
            result.issues.append("The draft looks unfinished: it needs an introduction, full sections and a summary, with no placeholders.")

        # call 2: claims vs research notes
        if notes_text.strip():
            c = decide(
                "claims_check",
                {"draft": draft_text[:14000], "notes": notes_text[:16000]},
                {
                    "claims_supported": _noul(
                        "Are the factual claims in `draft` supported by `notes`, with no clearly invented facts, incidents or statistics?",
                        "The claims are supported by the notes.",
                        "The draft contains claims, incidents or numbers that the notes do not support.",
                    )
                },
            )
            claims = float(c["claims_supported"]["noul"])
            result.details.append(f"claims supported p={claims:.2f} (min {claims_min})")
            if claims < claims_min:
                result.issues.append("Some claims are not supported by research/notes.md: remove them or research them and record the source.")
        else:
            result.details.append("claims check skipped (no research notes)")
    except (JevUnavailable, KeyError, ValueError) as exc:
        result.skipped = True
        result.details.append(f"Jev checks skipped: {exc}")

    result.passed = not result.issues
    return result
