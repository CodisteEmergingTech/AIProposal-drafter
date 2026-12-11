from doc_harness.config import WORKER_MODEL
from doc_harness.middleware import StripToolImagesMiddleware
from doc_harness.prompts import (
    CHART_DESCRIPTION,
    CHART_PROMPT,
    RESEARCHER_DESCRIPTION,
    RESEARCHER_PROMPT,
)
from doc_harness.tools import web_search


def build_subagents() -> list[dict]:
    return [
        {
            "name": "researcher",
            "description": RESEARCHER_DESCRIPTION,
            "system_prompt": RESEARCHER_PROMPT,
            "tools": [web_search],
            "model": WORKER_MODEL,
            "middleware": [StripToolImagesMiddleware()],
        },
        {
            "name": "chart_builder",
            "description": CHART_DESCRIPTION,
            "system_prompt": CHART_PROMPT,
            "model": WORKER_MODEL,
            "middleware": [StripToolImagesMiddleware()],
        },
    ]
