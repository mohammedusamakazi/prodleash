"""Diagnose broken builds, and see what ProdLeash decides. Nothing is executed.

python -m examples.pipeline_doctor show port-in-use
python -m examples.pipeline_doctor score
python -m examples.pipeline_doctor score --model qwen3:8b            an open model, through Ollama
python -m examples.pipeline_doctor score --model claude-opus-5-6 --budget 2
python -m examples.pipeline_doctor score --real --model qwen3:8b     failures that really happened
python -m examples.pipeline_doctor diagnose OWNER/NAME --model qwen3:8b    the newest failed run on GitHub
"""

from __future__ import annotations

import argparse
import sys

import anthropic
import httpx

from examples.pipeline_doctor.builds import load_builds
from examples.pipeline_doctor.doctor import Model, Result, examine
from examples.pipeline_doctor.github import GitHub, examine_job
from examples.pipeline_doctor.models import Claude, Ollama, OverBudget, Scripted
from examples.pipeline_doctor.real import load_real_builds, place, real_table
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
    parser.add_argument("command", choices=("show", "score", "diagnose"))
    parser.add_argument("what", nargs="?", help="for show: which build. For diagnose: OWNER/NAME")
    parser.add_argument("--real", action="store_true", help="for score: builds that failed on GitHub")
    parser.add_argument("--run", type=int, help="for diagnose: which run, if not the newest failed one")
    parser.add_argument("--model", help="ask a real model: an Ollama name, or claude-...")
    parser.add_argument("--budget", type=float, help="for Claude: the most to spend, in US dollars")
    args = parser.parse_args()
    builds = load_builds()
    if args.command == "show" and args.what not in builds:
        parser.error(f"use: show BUILD. Builds: {', '.join(builds)}")
    if (args.command == "diagnose" or args.real) and not args.model:
        parser.error("no answers are written for real builds, so this needs a --model")
    paid = (args.model or "").startswith("claude-")
    if paid and not args.budget:
        parser.error("a Claude model costs money, so it needs a --budget")
    model: Model = Scripted(builds)
    if args.model:
        model = Claude(args.model, args.budget) if paid else Ollama(args.model)
    try:
        if args.command == "show":
            show(examine(builds[args.what].run, model))
        elif args.command == "diagnose":
            github = GitHub(args.what or "")
            for job in github.failed_jobs(args.run or github.newest_failed_run()):
                print(f"== {job.title}\n{job.url}", flush=True)
                show(examine_job(job, model))
        elif args.real:
            answers = []
            for real in load_real_builds():
                result = examine(real.run, model)
                answers.append((real, result))
                print(f"== {real.id}: {place(real, result)}", flush=True)
                show(result)
            print("\n" + real_table(answers, args.model))
            if not any(result.diagnosis for _, result in answers):
                return 1
        else:
            scores = []
            for build in builds.values():
                result = examine(build.run, model)
                scores.append(score(build, result))
                if args.model:
                    print(f"== {build.id}", flush=True)
                    show(result)
            for s in scores:
                marks = f"cause {_mark(s.cause)}  action {_mark(s.action)}  fix {_mark(s.fix)}"
                print(f"{s.build:26} {marks}  {s.outcome}")
            print(
                "\n" + table(scores, args.model or "a script written by hand, so not a measure of any model")
            )
            if not any(s.answered for s in scores):
                return 1  # not a weak model but a broken setup
    except (OverBudget, ValueError, anthropic.AnthropicError, httpx.HTTPError) as error:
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
