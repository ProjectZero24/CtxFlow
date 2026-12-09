"""Command-line entry point for the context-selector benchmark.

Examples::

    # Fast, deterministic fallback (no model download).
    python -m researchos.eval.selector --systems greedy,heuristic

    # Compare greedy with the real Laya checkpoint.
    python -m researchos.eval.selector --systems greedy,laya --json

    # End-to-end store retrieval instead of controlled over-retrieval.
    python -m researchos.eval.selector --systems greedy,heuristic --candidates store
"""

from __future__ import annotations

import argparse
import asyncio
import json
import sys
from typing import Optional, Sequence

from researchos.eval.selector_benchmark import (
    SelectorBenchmarkRunner,
    _system_alias,
)
from researchos.eval.selector_dataset import get_default_selector_benchmark


def _parse_systems(raw: str) -> tuple[str, ...]:
    systems = tuple(
        _system_alias(part) for part in raw.split(",") if part.strip()
    )
    if not systems:
        raise argparse.ArgumentTypeError("at least one system is required")
    return systems


def main(argv: Optional[Sequence[str]] = None) -> int:
    parser = argparse.ArgumentParser(
        prog="researchos-selector-eval",
        description=(
            "Benchmark CtxFlow context selection with and without Laya on the "
            "versioned selector suite."
        ),
    )
    parser.add_argument(
        "--systems",
        type=_parse_systems,
        default=("greedy", "laya:heuristic"),
        help=(
            "Comma-separated systems: greedy, heuristic, laya, auto "
            "(default: greedy,heuristic)."
        ),
    )
    parser.add_argument(
        "--candidates",
        choices=("all", "store"),
        default="all",
        help=(
            "'all' over-retrieves every case memory so the selector is isolated; "
            "'store' uses real in-memory retrieval (default: all)."
        ),
    )
    parser.add_argument(
        "--candidate-limit",
        type=int,
        default=200,
        help="Maximum candidates retrieved per case (default: 200).",
    )
    parser.add_argument(
        "--categories",
        default="",
        help="Optional comma-separated category filter.",
    )
    parser.add_argument(
        "--limit",
        type=int,
        default=0,
        help="Optional cap on the number of cases (default: all).",
    )
    parser.add_argument(
        "--json",
        action="store_true",
        help="Emit the full report as JSON instead of markdown tables.",
    )
    parser.add_argument(
        "--out",
        default="",
        help="Optional path to write the JSON report to.",
    )
    parser.add_argument(
        "--quiet",
        action="store_true",
        help="Suppress per-case progress output.",
    )
    args = parser.parse_args(argv)

    suite = get_default_selector_benchmark()
    cases = list(suite.cases)
    if args.categories:
        wanted = {
            part.strip() for part in args.categories.split(",") if part.strip()
        }
        cases = [case for case in cases if case.category in wanted]
        if not cases:
            parser.error(
                f"no cases match categories {sorted(wanted)}; "
                f"available: {sorted({case.category for case in suite.cases})}"
            )
    if args.limit > 0:
        cases = cases[: args.limit]
    suite = type(suite)(
        name=suite.name, version=suite.version, cases=tuple(cases)
    )

    def progress(index: int, total: int, case_id: str) -> None:
        if not args.quiet:
            print(
                f"[{index}/{total}] {case_id}",
                file=sys.stderr,
                flush=True,
            )

    runner = SelectorBenchmarkRunner(
        suite,
        candidate_mode=args.candidates,
        candidate_limit=args.candidate_limit,
    )
    report = asyncio.run(runner.run(args.systems, progress=progress))

    if args.out:
        with open(args.out, "w", encoding="utf-8") as handle:
            json.dump(report.to_dict(), handle, indent=2)
            handle.write("\n")

    if args.json:
        json.dump(report.to_dict(), sys.stdout, indent=2)
        sys.stdout.write("\n")
    else:
        print(f"Selector suite: {report.suite_name} v{report.suite_version}")
        print(
            f"Cases: {len(cases)} | Candidates: {report.candidate_mode} "
            f"(limit {report.candidate_limit})"
        )
        env = report.environment
        print(
            f"Run: {env.get('run_at_utc')} | laya {env.get('laya_version') or 'not installed'}"
            f" | device {env.get('device')} | Python {env.get('python')}"
        )
        print()
        print(report.format_markdown())
        print()
        print("### By category")
        print()
        print(report.format_category_markdown())
        if args.out:
            print(f"\nJSON report written to {args.out}")

    return 0


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
