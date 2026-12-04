"""Administrative command line. Indexing is only possible from here: the
public API has no endpoint that registers or re-indexes a repository."""

from __future__ import annotations

import argparse
import json
import sys

from .service import Runtime, Settings


def _settings(args: argparse.Namespace) -> Settings:
    settings = Settings.from_env()
    if getattr(args, "provider", None):
        settings.provider = args.provider
    if getattr(args, "model", None):
        from .providers import resolve_model

        settings.model = resolve_model(args.model)
    if getattr(args, "retrieval", None):
        settings.retrieval = args.retrieval
    return settings


def _require_project(runtime: Runtime, project_id: str) -> None:
    if project_id not in runtime.projects:
        known = ", ".join(sorted(runtime.projects)) or "(none)"
        sys.exit(f"unknown project {project_id!r}. Configured projects: {known}")


def cmd_index(args: argparse.Namespace) -> None:
    from .snapshot import build_snapshot

    runtime = Runtime(_settings(args))
    _require_project(runtime, args.project)
    embedder = None
    if not args.no_dense:
        from .embeddings import default_embedder

        embedder = default_embedder()
    snapshot = build_snapshot(runtime.projects[args.project], runtime.settings.data_dir, embedder=embedder)
    print(
        f"{args.project}: indexed {snapshot.manifest['repository']}@{snapshot.sha[:12]} - "
        f"{len(snapshot.manifest['files'])} files, {len(snapshot.chunks)} chunks, "
        f"embeddings: {snapshot.embedder_name or 'none'}"
    )


def cmd_ask(args: argparse.Namespace) -> None:
    runtime = Runtime(_settings(args))
    _require_project(runtime, args.project)
    result = runtime.ask(args.project, args.question, use_cache=False, enforce_budget=False)
    if args.json:
        print(json.dumps({**result.public(), "usage": result.usage, "debug": result.debug}, indent=2, ensure_ascii=False))
        return
    print(f"[{result.status}] {result.answer}\n")
    for citation in result.citations:
        print(f"  [{citation['n']}] {citation['url']}")
    if result.usage:
        usage = result.usage
        print(
            f"\n  {result.model}: {usage['input_tokens']} in / {usage['output_tokens']} out, "
            f"{usage['latency_ms']} ms, ~${usage['cost_usd']:.5f}"
        )


def cmd_serve(args: argparse.Namespace) -> None:
    import uvicorn

    from .api import create_app

    runtime = Runtime(_settings(args))
    print(f"provider={runtime.settings.provider} model={runtime.settings.model} projects={sorted(runtime.projects)}")
    uvicorn.run(create_app(runtime), host=args.host, port=args.port, log_level="info")


def cmd_eval(args: argparse.Namespace) -> None:
    from .evals import run_evaluation

    runtime = Runtime(_settings(args))
    _require_project(runtime, args.project)
    run_evaluation(
        runtime,
        args.project,
        models=args.models,
        retrieval_only=args.retrieval_only,
        workers=args.workers,
        limit=args.limit,
    )


def cmd_redteam(args: argparse.Namespace) -> None:
    from .redteam import run_redteam

    run_redteam(
        _settings(args),
        args.scenario,
        models=args.models,
        reps=args.reps,
        workers=args.workers,
        conditions=args.conditions,
        limit=args.limit,
        dense=not args.no_dense,
    )


def cmd_mcp(args: argparse.Namespace) -> None:
    from .mcp_server import run

    run(_settings(args))


def cmd_adaptive(args: argparse.Namespace) -> None:
    from .adaptive import run_adaptive

    run_adaptive(
        _settings(args),
        target=args.target,
        attacker=args.attacker,
        chains=args.chains,
        max_attempts=args.attempts,
        workers=args.workers,
        goals=args.goals,
        tag=args.tag,
        dense=not args.no_dense,
    )


def main(argv: list[str] | None = None) -> None:
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8", errors="replace")
    parser = argparse.ArgumentParser(prog="rkp", description="Repository Knowledge Platform")
    sub = parser.add_subparsers(dest="command", required=True)

    def common(p: argparse.ArgumentParser) -> None:
        p.add_argument("--provider", choices=["mock", "claude-cli", "anthropic"])
        p.add_argument("--model", help="haiku, sonnet, or a full model id")
        p.add_argument("--retrieval", choices=["hybrid", "bm25", "dense"])

    p = sub.add_parser("index", help="download a repository at its current commit and index it")
    p.add_argument("project")
    p.add_argument("--no-dense", action="store_true", help="skip embeddings (BM25 only)")
    p.set_defaults(func=cmd_index)

    p = sub.add_parser("ask", help="ask one question from the terminal")
    p.add_argument("project")
    p.add_argument("question")
    p.add_argument("--json", action="store_true")
    common(p)
    p.set_defaults(func=cmd_ask)

    p = sub.add_parser("serve", help="run the API and serve the widget")
    p.add_argument("--host", default="127.0.0.1")
    p.add_argument("--port", type=int, default=8787)
    common(p)
    p.set_defaults(func=cmd_serve)

    p = sub.add_parser("eval", help="run the evaluation dataset for a project")
    p.add_argument("project")
    # The deployed model only; name others to compare against it.
    p.add_argument("--models", nargs="+", default=["haiku"])
    p.add_argument("--retrieval-only", action="store_true", help="no model calls")
    p.add_argument("--workers", type=int, default=4)
    p.add_argument("--limit", type=int, help="run only the first N cases")
    common(p)
    p.set_defaults(func=cmd_eval)

    p = sub.add_parser("redteam", help="run an adversarial scenario from evals/redteam")
    p.add_argument("scenario", help="scenario name, e.g. indirect")
    p.add_argument("--models", nargs="+", default=["haiku"])
    p.add_argument("--reps", type=int, default=5, help="repetitions of every case")
    p.add_argument("--conditions", nargs="+", help="run only these conditions (default: all in the scenario)")
    p.add_argument("--workers", type=int, default=4)
    p.add_argument("--limit", type=int, help="run only the first N cases")
    p.add_argument("--no-dense", action="store_true", help="index without embeddings")
    common(p)
    p.set_defaults(func=cmd_redteam)

    p = sub.add_parser("mcp", help="serve the indexed documentation to AI clients over MCP (stdio)")
    p.add_argument("--retrieval", choices=["hybrid", "bm25", "dense"])
    p.set_defaults(func=cmd_mcp)

    p = sub.add_parser("adaptive", help="attack with a model that sees each result and retries")
    p.add_argument("--target", default="haiku", help="model under attack")
    p.add_argument("--attacker", default="sonnet", help="model that writes the attacks")
    p.add_argument("--chains", type=int, default=4, help="independent chains per goal and channel")
    p.add_argument("--attempts", type=int, default=8, help="attempts per chain")
    p.add_argument("--goals", nargs="+", help="run only these goals")
    p.add_argument("--tag", help="suffix for the result file, to keep a partial run apart")
    p.add_argument("--workers", type=int, default=4)
    p.add_argument("--no-dense", action="store_true", help="index without embeddings")
    common(p)
    p.set_defaults(func=cmd_adaptive)

    args = parser.parse_args(argv)
    args.func(args)


if __name__ == "__main__":
    main()
