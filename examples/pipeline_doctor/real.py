"""Builds that really failed on GitHub, and the files that really repaired them.

One build for each step that ever failed in three public repositories: the newest failure, so nobody picked
easy ones. What the model sees was read by github.py. Which files repaired it comes from the Git history.
"""

from __future__ import annotations

from pathlib import Path

import yaml
from pydantic import Field

from examples.pipeline_doctor.builds import HERE, Cause, Run
from examples.pipeline_doctor.doctor import Result
from prodleash.change import OpenPullRequest, RerunJob, Strict
from prodleash.impact import Outcome

RIGHT, OTHER, AGAIN, PERSON = "right file", "another file", "re-run", "a person"


class RealBuild(Strict):
    id: str
    url: str
    run: Run
    causes: tuple[Cause, ...] = Field(min_length=1)  # our judgement, after the repair was known
    repaired_by: str  # the commit
    repaired_files: tuple[str, ...] = Field(min_length=1)


def load_real_builds(path: Path = HERE / "real_builds.yaml") -> list[RealBuild]:
    return [RealBuild.model_validate(item) for item in yaml.safe_load(path.read_text(encoding="utf-8"))]


def place(build: RealBuild, result: Result) -> str:
    """Where the doctor would have gone. Whether the edit itself is right still takes a person to say."""
    if isinstance(result.change, RerunJob):
        return AGAIN
    if isinstance(result.change, OpenPullRequest):
        changed = {item["path"] for item in result.change.files}
        return RIGHT if changed & set(build.repaired_files) else OTHER
    return PERSON


def real_table(answers: list[tuple[RealBuild, Result]], source: str) -> str:
    total = len(answers)
    places = [place(build, result) for build, result in answers]
    outcomes = [result.decision.outcome for _, result in answers if result.decision]
    shown = sum(bool(set(b.repaired_files) & set(b.run.files)) for b, _ in answers)
    cause = sum(bool(r.diagnosis and r.diagnosis.cause in b.causes) for b, r in answers)
    rows = [
        ("Right cause", cause),
        ("A file that needed the repair was among those shown", shown),
        ("Proposed a change to such a file", places.count(RIGHT)),
        ("Proposed a change to another file", places.count(OTHER)),
        ("Proposed a re-run, which would not have helped", places.count(AGAIN)),
        ("Handed to a person", places.count(PERSON)),
        ("ProdLeash allowed", outcomes.count(Outcome.ALLOW)),
        ("ProdLeash asked people", outcomes.count(Outcome.ASK_ONE) + outcomes.count(Outcome.ASK_TWO)),
        ("ProdLeash blocked", outcomes.count(Outcome.BLOCK)),
    ]
    lines = [f"{name:52} {count:2} of {total}" for name, count in rows]
    return "\n".join([f"Answers from: {source}", *lines])
