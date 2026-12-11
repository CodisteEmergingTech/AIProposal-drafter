# doc-harness-poc

Local Plan-and-Artifact document generator (Deep Agents + OpenRouter + Tavily).

## Run
```bash
cp .env.example .env        # fill in the keys
uv sync
uv run doc-harness --doctor # checks keys, LibreOffice, model IDs
uv run doc-harness          # or: uv run doc-harness --topic "..."
```
Options: `--keep-workspace` (do not archive/clear `workspace/`), `--skip-checks`.
Each run archives the previous `workspace/` to `runs/<timestamp>/` and starts clean.

## Branding
Edit `make_template.py` (fonts, colors, margins) and run `uv run python make_template.py`,
or open `templates/company_template.docx` in Word, add a logo/header, and save.

## Optional
Pin Python 3.12 for best library compatibility: `uv python pin 3.12 && uv sync`.

## Jev decision layer (v0.3)
Uses `typesafe/jev-1.14` through OpenRouter's Decisions API (same `OPENROUTER_API_KEY`).
- **Source filtering:** each logged search result gets a yes/no relevance score; only relevant ones go in References.
- **Draft quality gate:** before you review the draft, Jev scores plain English, completeness, on-topic and claims-vs-notes; page length is checked in code. Failed drafts are sent back to the supervisor (max 2 times).
- Thresholds are in `.env` (`JEV_*`). Every answer is logged to `workspace/research/jev_log.jsonl`.
- If Jev is disabled or unreachable (`JEV_ENABLED=false`, no credits, network), the pipeline falls back to URL matching and skips the gate.

## References and links
References are built from real search results only (never LLM-typed URLs), shown as `Title: full URL`, and clickable in both DOCX and PDF.

## Templates
`templates/` holds three examples. Pick one per run:
```bash
uv run doc-harness --template educational_double_column   # A4, two columns, facing pages
uv run doc-harness --template northwind_template          # serif, single column
uv run doc-harness                                         # default: company_template.docx
```
The educational template shows every format: cover band, title, sections (Heading 1), sub-sections (Heading 2/3),
bullets, numbered lists, callouts, tables, figures with captions, and code. In multi-column templates the
title, tables, figures and code blocks span the full page width automatically. Table and callout colours
follow the template's Heading 1 / Heading 2 colours. Rebuild it with `uv run python make_template_edu.py`.
