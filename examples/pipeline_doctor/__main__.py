"""Diagnose broken builds, and see what ProdLeash decides. Nothing is executed.

python -m examples.pipeline_doctor show port-in-use
python -m examples.pipeline_doctor score
python -m examples.pipeline_doctor score --model claude-opus-5-6 --budget 2
"""

from __future__ import annotations

import argparse
import sys

import anthropic

from examples.pipeline_doctor.builds import load_builds
from examples.pipeline_doctor.doctor import Model, Result, examine
from examples.pipeline_doctor.models import PRICES, Claude, OverBudget, Scripted
from examples.pipeline_doctor.score import score, table
from prodleash.change import OpenPullRequest
from prodleash.redact import redact


def show(result: Result) -> None:
    if found := result.diagnosis:
        print(f"{found.cause}: {redact(found.explanation)}")
        for line in found.evidence:
            print(f"  log: {redact(line)}")
        print(f"proposes: {found.action}")
    if isinstance(result.change, OpenPullRequest):
        for item in result.change.files:
            print(f"  {item['path']}")
            for line in item["diff"].splitlines():
                print(f"    {redact(line)}")
    if result.decision:
        print(f"ProdLeash: {result.decision.outcome.name}")
        for reason in result.decision.reasons:
            print(f"  - {reason}")
    else:
        print(f"for a person: {result.stopped}")
    print("shadow mode: nothing was executed")


def main() -> int:
    parser = argparse.ArgumentParser(prog="pipeline_doctor")
    parser.add_argument("command", choices=("show", "score"))
    parser.add_argument("build", nargs="?", help="for show: which build")
    parser.add_argument("--model", choices=sorted(PRICES), help="ask a real model; this costs money")
    parser.add_argument("--budget", type=float, help="with --model: the most to spend, in US dollars")
    args = parser.parse_args()
    builds = load_builds()
    if (args.command == "show") != (args.build in builds):
        parser.error(f"use: show BUILD, or: score. Builds: {', '.join(builds)}")
    if args.model and not args.budget:
        parser.error("--model needs a --budget")
    model: Model = Claude(args.model, args.budget) if args.model else Scripted(builds)
    try:
        if args.command == "show":
            show(examine(builds[args.build].run, model))
        else:
            scores = [score(build, examine(build.run, model)) for build in builds.values()]
            for s in scores:
                print(f"{s.build:26} cause {_mark(s.cause)}  action {_mark(s.action)}  fix {_mark(s.fix)}")
            print(
                "\n" + table(scores, args.model or "a script written by hand, so not a measure of any model")
            )
    except (OverBudget, anthropic.AnthropicError) as error:
        print(f"stopped: {type(error).__name__}: {error}", file=sys.stderr)
        return 2
    finally:
        if isinstance(model, Claude):
            print(f"spent at most ${model.spent_usd:.3f}", file=sys.stderr)
    return 0


def _mark(value: bool | None) -> str:
    return "-    " if value is None else "right" if value else "wrong"


if __name__ == "__main__":
    raise SystemExit(main())
