import argparse
import os
import uuid

from langgraph.types import Command

from doc_harness.agent import create_document_agent
from doc_harness.config import ensure_workspace, get_template_path, reset_workspace, resolve_template
from doc_harness.decision import evaluate_draft
from doc_harness.doctor import run_checks


MAX_GATE_LOOPS = 2


def main() -> None:
    parser = argparse.ArgumentParser(description="Local document generator (Deep Agents)")
    parser.add_argument("--topic", help="Document topic (skips the prompt)")
    parser.add_argument("--keep-workspace", action="store_true",
                        help="Do not archive/clear workspace/ before this run")
    parser.add_argument("--template", help="Template .docx (path, or file name inside templates/)")
    parser.add_argument("--skip-checks", action="store_true", help="Skip startup checks")
    parser.add_argument("--doctor", action="store_true", help="Run checks and exit")
    args = parser.parse_args()

    if args.template:
        found = resolve_template(args.template)
        if not found:
            raise SystemExit(f"Template not found: {args.template} (looked in the path and in templates/)")
        os.environ["DOC_TEMPLATE"] = str(found)
    template = get_template_path()
    if template.is_file():
        print(f"Using template: {template.name}")
    else:
        print(f"[WARN ] Template not found ({template}). Output will use plain Word defaults.")

    if args.doctor:
        raise SystemExit(0 if run_checks() else 1)
    if not args.skip_checks and not run_checks(verbose=False):
        raise SystemExit("Fix the errors above and run again (or use --skip-checks).")

    topic = (args.topic or input("\nEnter document topic: ")).strip()
    if not topic:
        print("No topic entered. Exiting.")
        return

    if args.keep_workspace:
        workspace = ensure_workspace()
    else:
        archived = reset_workspace()
        workspace = ensure_workspace()
        if archived:
            print(f"Previous run archived to: {archived}")

    agent = create_document_agent()
    config = {
        "configurable": {"thread_id": f"doc-run-{uuid.uuid4().hex[:8]}"},
        "run_name": "doc-harness-cli",
        "tags": ["local-poc", "deepagents"],
    }

    try:
        print("\nRunning supervisor and subagents...\n")
        state = agent.invoke({"messages": [{"role": "user", "content": topic}]}, config=config)

        gate_loops = 0
        while state.get("__interrupt__"):
            # Jev quality gate runs BEFORE the human sees the draft.
            draft = workspace / "draft.md"
            notes = workspace / "research" / "notes.md"
            gate = evaluate_draft(
                topic,
                draft.read_text(encoding="utf-8") if draft.exists() else "",
                notes.read_text(encoding="utf-8") if notes.exists() else "",
            )
            if not gate.passed and gate_loops < MAX_GATE_LOOPS:
                gate_loops += 1
                print(f"\n[Jev gate] attempt {gate_loops}/{MAX_GATE_LOOPS}: draft sent back for revision")
                print(gate.summary())
                decision = {"type": "reject", "message": gate.feedback()}
                state = agent.invoke(Command(resume={"decisions": [decision]}), config=config)
                continue

            print("\n" + "=" * 60)
            print("MARKDOWN REVIEW PAUSE")
            print(f"Draft file: {workspace / 'draft.md'}")
            print(f"Assets dir: {workspace / 'assets'}")
            print(gate.summary())
            if not gate.passed:
                print("  (gate still reports issues after automatic revisions - please review carefully)")
            print("=" * 60)

            choice = input("\nApprove and render DOCX/PDF? [a]pprove or enter revision notes: ").strip()
            if choice.lower() in {"a", "approve", "y", "yes"}:
                decision = {"type": "approve"}
            else:
                decision = {
                    "type": "reject",
                    "message": choice or "Please revise draft.md before rendering.",
                }
            state = agent.invoke(Command(resume={"decisions": [decision]}), config=config)
    except KeyboardInterrupt:
        print("\nStopped. Files so far are in:", workspace)
        return

    print("\nCompleted:\n")
    print(state["messages"][-1].content)
    out = workspace / "output"
    for name in ("final_document.docx", "final_document.pdf"):
        if (out / name).exists():
            print(f"  -> {out / name}")


if __name__ == "__main__":
    main()
