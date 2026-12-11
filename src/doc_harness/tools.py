import json
import os
import re
import subprocess
import time

from langchain_core.tools import tool
from tavily import TavilyClient

from doc_harness.config import WORKSPACE_DIR, ensure_workspace, get_template_path
from doc_harness.decision import JevUnavailable, filter_sources
from doc_harness.renderer import (
    docx_link_urls,
    find_office_binary,
    inject_pdf_links,
    pdf_link_uris,
    referenced_images,
    render_markdown,
)

SOURCES_FILE = WORKSPACE_DIR / "research" / "sources.json"
SOURCES_HEADING = re.compile(r"^(#{1,3})\s*(sources|references)\b.*$", re.IGNORECASE | re.MULTILINE)


def _get_tavily_client() -> TavilyClient:
    api_key = os.environ.get("TAVILY_API_KEY")
    if not api_key:
        raise ValueError("TAVILY_API_KEY is not set in environment or .env")
    return TavilyClient(api_key=api_key)


def _log_sources(results: list[dict]) -> None:
    """Record every search result (title, URL, snippet) so references never depend on the LLM."""
    try:
        ensure_workspace()
        known = json.loads(SOURCES_FILE.read_text()) if SOURCES_FILE.exists() else []
        urls = {k["url"] for k in known}
        for r in results:
            url = r.get("url", "").strip()
            if url and url not in urls:
                known.append(
                    {
                        "title": (r.get("title") or url).strip(),
                        "url": url,
                        "snippet": (r.get("content") or "").strip()[:700],
                    }
                )
                urls.add(url)
        SOURCES_FILE.write_text(json.dumps(known, indent=2), encoding="utf-8")
    except Exception:
        pass  # logging must never break a search


def strip_sources_section(text: str) -> str:
    """Remove an LLM-written Sources/References section (its URLs are unverified)."""
    m = SOURCES_HEADING.search(text)
    if not m:
        return text
    level = len(m.group(1))
    rest = text[m.end():]
    nxt = re.search(rf"^#{{1,{level}}}\s", rest, re.MULTILINE)
    tail = rest[nxt.start():] if nxt else ""
    return text[: m.start()].rstrip() + "\n\n" + tail.lstrip()


def build_references(workspace, draft_text: str) -> tuple[str, str]:
    """Return (markdown, how) for a '## References' block built only from logged search results."""
    file = workspace / "research" / "sources.json"
    if not file.exists():
        return "", "no logged sources"
    try:
        sources = json.loads(file.read_text())
    except Exception:
        return "", "unreadable source log"
    if not sources:
        return "", "no logged sources"

    title_match = re.search(r"^#\s+(.+)$", draft_text, re.MULTILINE)
    topic = title_match.group(1).strip() if title_match else "technical guide"
    try:
        used = filter_sources(topic, draft_text, sources)
        how = f"Jev kept {len(used)} of {len(sources)} sources"
    except JevUnavailable as exc:
        notes = workspace / "research" / "notes.md"
        haystack = draft_text + (notes.read_text(encoding="utf-8") if notes.exists() else "")
        used = [x for x in sources if x["url"] in haystack] or sources
        how = f"URL match kept {len(used)} of {len(sources)} sources (Jev unavailable: {exc})"

    lines = ["", "## References", ""]
    for x in used:
        title = re.sub(r"[\[\]*_`]", "", x["title"]).strip() or x["url"]
        lines.append(f"- {title}: {x['url']}")
    return "\n".join(lines) + "\n", how


@tool
def web_search(query: str) -> str:
    """Search the web for technical documentation, tutorials, and verified facts."""
    last_error = ""
    for attempt in range(2):
        try:
            client = _get_tavily_client()
            response = client.search(query=query, max_results=5, include_raw_content=False)
            break
        except ValueError as exc:  # missing API key: retrying will not help
            return f"Search unavailable: {exc}"
        except Exception as exc:  # network / API errors
            last_error = str(exc)
            time.sleep(1.5)
    else:
        return f"Search failed after retries: {last_error}. Continue with what you already know and say so in the notes."

    results = response.get("results", [])
    if not results:
        return "No search results found."
    _log_sources(results)

    formatted = []
    for item in results:
        formatted.append(
            f"### {item.get('title', 'Untitled')}\n"
            f"URL: {item.get('url', '')}\n"
            f"{item.get('content', '').strip()}\n"
        )
    return "\n".join(formatted)


@tool
def render_final_documents(markdown_rel_path: str = "draft.md") -> str:
    """Convert approved Markdown and assets into branded DOCX and PDF files."""
    workspace = ensure_workspace().resolve()
    md_path = (workspace / markdown_rel_path).resolve()
    if workspace not in md_path.parents:
        return "Error: Markdown path must be inside the workspace directory."
    if not md_path.exists():
        return f"Error: Markdown file not found at {md_path}"

    text = md_path.read_text(encoding="utf-8")
    missing = [rel for rel in referenced_images(text) if not (workspace / rel).resolve().exists()]
    if missing:
        return (
            "Error: these chart images referenced in draft.md do not exist: "
            + ", ".join(missing)
            + ". Ask `chart_builder` to create them (check with `ls assets`), then call this tool again."
        )

    output_dir = workspace / "output"
    output_dir.mkdir(parents=True, exist_ok=True)
    docx_path = output_dir / "final_document.docx"
    pdf_path = output_dir / "final_document.pdf"

    # References come only from real, logged search results (never from LLM-typed URLs).
    refs, how = build_references(workspace, text)
    render_input = md_path
    if refs:
        render_input = output_dir / "_render_input.md"
        render_input.write_text(strip_sources_section(text).rstrip() + "\n" + refs, encoding="utf-8")
    render_markdown(render_input, workspace, get_template_path(), docx_path)
    if render_input != md_path:
        render_input.unlink(missing_ok=True)
    note = f" References: {how}." if refs else ""

    office = find_office_binary()
    if not office:
        return f"Saved DOCX to {docx_path}. LibreOffice not found, so PDF was skipped.{note}"
    try:
        subprocess.run(
            [office, "--headless", "--convert-to", "pdf", str(docx_path), "--outdir", str(output_dir)],
            check=True,
            capture_output=True,
            text=True,
            timeout=180,
        )
    except subprocess.TimeoutExpired:
        return f"Saved DOCX to {docx_path}, but PDF conversion timed out.{note}"
    except subprocess.CalledProcessError as exc:
        return f"Saved DOCX to {docx_path}, but PDF conversion failed: {exc.stderr.strip()}{note}"

    # Some LibreOffice versions drop hyperlinks in the PDF; add any that are missing.
    added = 0
    try:
        added = inject_pdf_links(pdf_path, docx_link_urls(docx_path))
    except Exception:
        pass
    uris = pdf_link_uris(pdf_path)
    links = ""
    if uris is not None:
        links = f" The PDF contains {len(uris)} clickable link(s)" + (
            f" ({added} added by the link fixer)." if added else "."
        )
    return f"Saved DOCX to {docx_path} and PDF to {pdf_path}.{note}{links}"
