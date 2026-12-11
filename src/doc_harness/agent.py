from deepagents import create_deep_agent
from deepagents.backends import LocalShellBackend
from langgraph.checkpoint.memory import InMemorySaver
from doc_harness.config import PROJECT_ROOT, SUPERVISOR_MODEL, ensure_workspace
from doc_harness.middleware import StripToolImagesMiddleware
from doc_harness.prompts import SUPERVISOR_PROMPT
from doc_harness.subagents import build_subagents
from doc_harness.tools import render_final_documents


def create_document_agent():
    workspace = ensure_workspace()
    backend = LocalShellBackend(root_dir=str(workspace), virtual_mode=True)
    checkpointer = InMemorySaver()
    memory_file = PROJECT_ROOT / "AGENTS.md"

    return create_deep_agent(
        model=SUPERVISOR_MODEL,
        system_prompt=SUPERVISOR_PROMPT,
        tools=[render_final_documents],
        subagents=build_subagents(),
        backend=backend,
        memory=[str(memory_file)] if memory_file.exists() else None,
        middleware=[StripToolImagesMiddleware()],
        checkpointer=checkpointer,
        interrupt_on={"render_final_documents": True},
    )
