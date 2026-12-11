"""Startup checks: API keys, LibreOffice, and OpenRouter model IDs."""
import json
import os
import urllib.request

from doc_harness.decision import JevUnavailable, decide, jev_enabled, jev_model
from doc_harness.config import SUPERVISOR_MODEL, WORKER_MODEL
from doc_harness.renderer import find_office_binary


def _model_ids() -> set[str] | None:
    try:
        with urllib.request.urlopen("https://openrouter.ai/api/v1/models", timeout=8) as r:
            return {m["id"] for m in json.load(r).get("data", [])}
    except Exception:
        return None


def run_checks(verbose: bool = True) -> bool:
    """Print warnings. Returns False only if a required key is missing."""
    ok = True
    for key in ("OPENROUTER_API_KEY", "TAVILY_API_KEY"):
        if not os.environ.get(key):
            print(f"[ERROR] {key} is not set. Add it to .env")
            ok = False
    if os.environ.get("LANGSMITH_TRACING", "").lower() == "true" and not os.environ.get("LANGSMITH_API_KEY"):
        print("[WARN ] LANGSMITH_TRACING=true but LANGSMITH_API_KEY is missing (tracing will not work).")

    if not find_office_binary():
        print("[WARN ] LibreOffice not found: PDF export will be skipped. Install: sudo apt install libreoffice-writer")
    elif verbose:
        print("[ OK  ] LibreOffice found.")

    ids = _model_ids()
    if ids is None:
        print("[WARN ] Could not reach OpenRouter to verify model IDs (skipped).")
    else:
        for label, value in (("SUPERVISOR_MODEL", SUPERVISOR_MODEL), ("WORKER_MODEL", WORKER_MODEL)):
            model_id = value.split(":", 1)[1] if value.startswith("openrouter:") else value
            if model_id in ids:
                if verbose:
                    print(f"[ OK  ] {label} = {model_id}")
            else:
                print(f"[ERROR] {label} '{model_id}' is not in OpenRouter's model list. Fix it in .env")
                ok = False

    if jev_enabled():
        try:
            decide(
                "doctor_ping",
                {"text": "ping"},
                {"ok": {"type": "noul", "instructions": "Is `text` a non-empty string?",
                        "criteria": {"true": "It is non-empty.", "false": "It is empty."}}},
                timeout=20,
            )
            if verbose:
                print(f"[ OK  ] Jev reachable ({jev_model()})")
        except JevUnavailable as exc:
            print(f"[WARN ] Jev not reachable ({exc}). Quality gate and source filter will use fallbacks.")
    else:
        print("[INFO ] Jev disabled (JEV_ENABLED=false): quality gate and source filter use fallbacks.")
    return ok
