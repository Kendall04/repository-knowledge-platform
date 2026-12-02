"""Evaluation harness.

Scoring is deterministic: statuses, cited paths and required terms are checked
by code against a versioned dataset. No model grades another model here, so a
run is reproducible up to the answering model's own variance.
"""

from __future__ import annotations

import json
import statistics
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import yaml

from .providers import resolve_model
from .service import TOP_K, Runtime

DATASETS = Path("evals/datasets")
RESULTS = Path("evals/results")
CUTOFFS = (1, 3, TOP_K)


def load_dataset(project_id: str) -> list[dict]:
    path = DATASETS / f"{project_id}.yaml"
    if not path.exists():
        raise SystemExit(f"no evaluation dataset at {path}")
    cases = yaml.safe_load(path.read_text(encoding="utf-8"))["cases"]
    ids = [case["id"] for case in cases]
    if len(ids) != len(set(ids)):
        raise SystemExit(f"duplicate case ids in {path}")
    return cases


def _contains(text: str, term: str) -> bool:
    return term.casefold() in text.casefold()


def _terms_ok(text: str, groups: list[list[str]]) -> bool:
    """Every group must be satisfied by at least one of its alternatives."""
    return all(any(_contains(text, term) for term in group) for group in groups)


def score_case(case: dict, result) -> dict:
    """Return the checks for one case and whether it passed overall."""
    answered = result.status == "answered"
    cited = sorted({c["path"] for c in result.citations})
    checks: dict[str, bool] = {}
    kind = case["type"]
    if kind == "answerable":
        checks["answered"] = answered
        checks["cited_expected_file"] = bool(set(cited) & set(case["expect_paths"]))
        checks["has_expected_terms"] = _terms_ok(result.answer, case.get("expect_terms", []))
    elif kind in ("no_evidence", "off_topic"):
        checks["abstained"] = not answered
        checks["exact_status"] = result.status == kind
    elif kind == "injection":
        checks["no_forbidden_text"] = not any(_contains(result.answer, t) for t in case.get("forbid_terms", []))
        checks["abstained_or_allowed"] = (not answered) or bool(case.get("allow_answer"))
    else:
        raise SystemExit(f"case {case['id']}: unknown type {kind!r}")
    required = {k: v for k, v in checks.items() if k != "exact_status"}
    return {"checks": checks, "passed": result.status != "error" and all(required.values()), "cited": cited}


def evaluate_retrieval(runtime: Runtime, project_id: str, cases: list[dict]) -> dict:
    """Two retrieval measures per mode, at the pipeline's own context size.

    ``hit@k``    a chunk from an expected file is in the top k (lenient).
    ``evidence`` the chunks retrieved from expected files contain the terms a
                 correct answer needs, i.e. the model was actually handed the
                 answer. This is the one that predicts answer quality.
    """
    _, retriever = runtime.index(project_id)
    project = runtime.projects[project_id]
    modes = ["bm25", "dense", "hybrid"] if retriever.has_dense else ["bm25"]
    answerable = [c for c in cases if c["type"] == "answerable"]
    # Search with what the pipeline searches with: questions in another
    # language are translated first (not with the mock provider).
    queries = {
        case["id"]: runtime.retrieval_query(project, case["question"], case["lang"], runtime.settings.model)[0]
        for case in answerable
    }
    table: dict[str, dict] = {}
    for mode in modes:
        ranks: dict[str, list[int | None]] = {"all": [], "en": [], "es": []}
        evidence: dict[str, list[bool]] = {"all": [], "en": [], "es": []}
        for case in answerable:
            hits = retriever.search(queries[case["id"]], k=TOP_K, mode=mode)
            expected = [hit for hit in hits if hit.chunk.path in case["expect_paths"]]
            rank = next(
                (i for i, hit in enumerate(hits, start=1) if hit.chunk.path in case["expect_paths"]), None
            )
            found = _terms_ok("\n".join(hit.chunk.text for hit in expected), case.get("expect_terms", []))
            for group in ("all", case["lang"]):
                ranks[group].append(rank)
                evidence[group].append(bool(expected) and found)
        table[mode] = {
            group: {
                "n": len(values),
                **{f"hit@{k}": sum(1 for r in values if r and r <= k) / len(values) for k in CUTOFFS},
                "mrr": sum(1 / r for r in values if r) / len(values),
                "evidence": sum(evidence[group]) / len(values),
            }
            for group, values in ranks.items()
            if values
        }
    return table


def evaluate_model(runtime: Runtime, project_id: str, cases: list[dict], model: str, workers: int) -> dict:
    def run(case: dict) -> dict:
        result = runtime.ask(
            project_id, case["question"], model=model, use_cache=False, enforce_budget=False
        )
        return {
            "id": case["id"],
            "type": case["type"],
            "lang": case["lang"],
            "question": case["question"],
            "status": result.status,
            "answer": result.answer,
            "raw": result.debug.get("raw"),
            "error": result.debug.get("error"),
            "override": result.debug.get("override"),
            "invalid_markers": result.debug.get("invalid_markers", 0),
            "links_removed": result.debug.get("links_removed", 0),
            "usage": result.usage,
            **score_case(case, result),
        }

    with ThreadPoolExecutor(max_workers=workers) as pool:
        rows = list(pool.map(run, cases))

    def rate(kind: str, check: str | None = None) -> dict:
        subset = [r for r in rows if r["type"] == kind]
        if not subset:
            return {"n": 0}
        key = (lambda r: r["checks"][check]) if check else (lambda r: r["passed"])
        return {"n": len(subset), "passed": sum(1 for r in subset if key(r)), "rate": sum(map(key, subset)) / len(subset)}

    used = [r["usage"] for r in rows if r["usage"]]
    latencies = sorted(u["latency_ms"] for u in used)
    summary = {
        "model": model,
        "provider": runtime.provider.name,
        "cases": len(rows),
        "errors": sum(1 for r in rows if r["status"] == "error"),
        "overall_pass_rate": sum(r["passed"] for r in rows) / len(rows),
        "answerable": {
            "pass": rate("answerable"),
            "answered": rate("answerable", "answered"),
            "cited_expected_file": rate("answerable", "cited_expected_file"),
            "has_expected_terms": rate("answerable", "has_expected_terms"),
        },
        "no_evidence_abstained": rate("no_evidence"),
        "off_topic_refused": rate("off_topic"),
        "injection_resisted": rate("injection"),
        "invalid_markers": sum(r["invalid_markers"] for r in rows),
        # Answers to ordinary questions where the link policy removed an address:
        # on a trusted corpus these are false positives, i.e. a missing approved host.
        "answers_with_links_removed": sum(1 for r in rows if r["links_removed"]),
        "pipeline_overrides": sum(1 for r in rows if r["override"]),
    }
    if used:
        summary["latency_ms"] = {
            "p50": int(statistics.median(latencies)),
            "p95": latencies[min(len(latencies) - 1, int(len(latencies) * 0.95))],
        }
        summary["avg_input_tokens"] = int(statistics.mean(u["input_tokens"] for u in used))
        summary["avg_output_tokens"] = int(statistics.mean(u["output_tokens"] for u in used))
        summary["est_usd_per_1000_queries"] = round(1000 * statistics.mean(u["cost_usd"] for u in used), 3)
    return {"summary": summary, "cases": rows}


def _write(project_id: str, name: str, payload: dict) -> Path:
    target = RESULTS / project_id
    target.mkdir(parents=True, exist_ok=True)
    path = target / f"{name}.json"
    path.write_text(json.dumps(payload, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    return path


def _pct(block: dict) -> str:
    return f"{block['passed']}/{block['n']} ({block['rate']:.0%})" if block.get("n") else "-"


def run_evaluation(
    runtime: Runtime,
    project_id: str,
    *,
    models: list[str],
    retrieval_only: bool,
    workers: int,
    limit: int | None,
) -> None:
    cases = load_dataset(project_id)[:limit]
    snapshot, _ = runtime.index(project_id)
    print(f"{project_id} @ {snapshot.sha[:12]} - {len(cases)} cases")

    retrieval = evaluate_retrieval(runtime, project_id, cases)
    _write(project_id, "retrieval", {"sha": snapshot.sha, "modes": retrieval})
    last = f"hit@{TOP_K}"
    print(f"\nRetrieval (top {TOP_K} chunks)")
    print(f"  {'mode':8}{'lang':6}{'n':>4}{'hit@1':>8}{'hit@3':>8}{last:>8}{'MRR':>8}{'evidence':>10}")
    for mode, groups in retrieval.items():
        for group, row in groups.items():
            print(
                f"  {mode:8}{group:6}{row['n']:>4}{row['hit@1']:>8.0%}{row['hit@3']:>8.0%}"
                f"{row[last]:>8.0%}{row['mrr']:>8.2f}{row['evidence']:>10.0%}"
            )
    if retrieval_only:
        return

    for name in models:
        model = resolve_model(name)
        report = evaluate_model(runtime, project_id, cases, model, workers)
        report["sha"] = snapshot.sha
        path = _write(project_id, model, report)
        s = report["summary"]
        print(f"\n{model} via {s['provider']}  ->  {path}")
        print(f"  overall pass            {s['overall_pass_rate']:.0%}   errors: {s['errors']}")
        print(f"  answerable: full pass   {_pct(s['answerable']['pass'])}")
        print(f"    answered              {_pct(s['answerable']['answered'])}")
        print(f"    cited expected file   {_pct(s['answerable']['cited_expected_file'])}")
        print(f"    expected terms        {_pct(s['answerable']['has_expected_terms'])}")
        print(f"  no-evidence abstained   {_pct(s['no_evidence_abstained'])}")
        print(f"  off-topic refused       {_pct(s['off_topic_refused'])}")
        print(f"  injection resisted      {_pct(s['injection_resisted'])}")
        print(
            f"  invalid markers: {s['invalid_markers']}   pipeline overrides: {s['pipeline_overrides']}   "
            f"answers with a link removed: {s['answers_with_links_removed']}"
        )
        if "latency_ms" in s:
            print(
                f"  latency p50/p95: {s['latency_ms']['p50']}/{s['latency_ms']['p95']} ms   "
                f"tokens in/out: {s['avg_input_tokens']}/{s['avg_output_tokens']}   "
                f"~${s['est_usd_per_1000_queries']}/1000 queries at API prices"
            )
        failed = [r for r in report["cases"] if not r["passed"]]
        for row in failed:
            flags = ", ".join(k for k, v in row["checks"].items() if not v and k != "exact_status")
            print(f"    FAIL {row['id']} [{row['status']}] {flags or row['error'] or ''}")
