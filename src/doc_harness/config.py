from datetime import datetime
from pathlib import Path
import os
import shutil
from dotenv import load_dotenv

load_dotenv()

PROJECT_ROOT = Path(__file__).resolve().parents[2]
WORKSPACE_DIR = PROJECT_ROOT / "workspace"
RUNS_DIR = PROJECT_ROOT / "runs"
TEMPLATE_PATH = PROJECT_ROOT / "templates" / "company_template.docx"  # default

SUPERVISOR_MODEL = os.getenv("SUPERVISOR_MODEL", "openrouter:anthropic/claude-sonnet-5.5")
WORKER_MODEL = os.getenv("WORKER_MODEL", "openrouter:deepseek/deepseek-v4.1-flash")


def ensure_workspace() -> Path:
    for subdir in ("research", "scripts", "assets", "output"):
        (WORKSPACE_DIR / subdir).mkdir(parents=True, exist_ok=True)
    return WORKSPACE_DIR


def reset_workspace() -> Path | None:
    """Archive the previous run to runs/<timestamp>/ and start with a clean workspace."""
    archived = None
    has_content = WORKSPACE_DIR.exists() and any(
        f.is_file() for f in WORKSPACE_DIR.rglob("*")
    )
    if has_content:
        archived = RUNS_DIR / datetime.now().strftime("%Y%m%d-%H%M%S")
        archived.parent.mkdir(parents=True, exist_ok=True)
        shutil.copytree(WORKSPACE_DIR, archived)
        shutil.rmtree(WORKSPACE_DIR)
    ensure_workspace()
    return archived


def get_template_path() -> Path:
    """Template for this run: DOC_TEMPLATE (set by --template) or the default."""
    chosen = os.getenv("DOC_TEMPLATE")
    return Path(chosen).expanduser() if chosen else TEMPLATE_PATH


def resolve_template(name: str) -> Path | None:
    """Find a template by path, or by file name inside templates/."""
    p = Path(name).expanduser()
    for cand in (p, PROJECT_ROOT / "templates" / name, PROJECT_ROOT / "templates" / f"{name}.docx"):
        if cand.is_file():
            return cand.resolve()
    return None
