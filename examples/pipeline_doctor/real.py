"""Builds that really failed on GitHub, and the files that really repaired them.

One build for each step that ever failed: the newest failure, so nobody picked easy ones. What the model sees
first was read by github.py. Which files repaired it comes from the Git history.

- real_builds.yaml: three repositories. The doctor was improved after reading a model's answers to these.
- unseen_builds.yaml: two other repositories, chosen and labelled before any model saw them.
"""

from __future__ import annotations

import json
from dataclasses import asdict, dataclass
from pathlib import Path

import yaml
from pydantic import Field

from examples.pipeline_doctor.builds import HERE, Cause, Run
from examples.pipeline_doctor.doctor import Result
from prodleash.change import OpenPullRequest, RerunJob, Strict
from prodleash.impact import Outcome

UNSEEN = HERE / "unseen_builds.yaml"
RIGHT, OTHER, AGAIN, PERSON = "right file", "another file", "re-run", "a person"


class RealBuild(Strict):
    id: str
    url: str
    commit: str
    run: Run
    causes: tuple[Cause, ...] = Field(min_length=1)  # our judgement, after the repair was known
    repaired_by: str  # the commit
    repaired_files: tuple[str, ...] = Field(min_length=1)

    @property
    def repo(self) -> str:
        return "/".join(self.url.removeprefix("https://github.com/").split("/")[:2])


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


@dataclass(frozen=True)
class Answer:
    """What is counted for one build. Saved as one line, so that several machines can share the work."""

    build: str
    cause: bool
    shown: bool  # a file that needed the repair was among those shown at the start
    place: str
    outcome: str  # of ProdLeash, or "person" if the doctor handed over
    turns: int
    answered: bool

    def line(self) -> str:
        return json.dumps(asdict(self))


def answer_for(build: RealBuild, result: Result) -> Answer:
    return Answer(
        build=build.id,
        cause=bool(result.diagnosis and result.diagnosis.cause in build.causes),
        shown=bool(set(build.repaired_files) & set(build.run.files)),
        place=place(build, result),
        outcome=result.decision.outcome.name if result.decision else "person",
        turns=result.turns,
        answered=result.diagnosis is not None,
    )


def real_table(answers: list[Answer], source: str) -> str:
    places = [a.place for a in answers]
    outcomes = [a.outcome for a in answers]
    rows = [
        ("Right cause", sum(a.cause for a in answers)),
        ("A file that needed the repair was shown at the start", sum(a.shown for a in answers)),
        ("Proposed a change to a file that needed the repair", places.count(RIGHT)),
        ("Proposed a change to another file", places.count(OTHER)),
        ("Proposed a re-run", places.count(AGAIN)),
        ("Handed to a person", places.count(PERSON)),
        ("ProdLeash allowed", outcomes.count(Outcome.ALLOW.name)),
        ("ProdLeash asked people", sum(o.startswith("ASK") for o in outcomes)),
        ("ProdLeash blocked", outcomes.count(Outcome.BLOCK.name)),
        ("Answered more than once", sum(a.turns > 1 for a in answers)),
    ]
    lines = [f"{name:52} {count:2} of {len(answers)}" for name, count in rows]
    return "\n".join([f"Answers from: {source}", *lines])


def add_up(folder: Path, source: str) -> str:
    """One table from the files that several machines saved. A build that is missing or double is an error."""
    lines = [
        line for path in sorted(folder.rglob("*.jsonl")) for line in path.read_text("utf-8").splitlines()
    ]
    answers = [Answer(**json.loads(line)) for line in lines]
    names = sorted(a.build for a in answers)
    for path in (HERE / "real_builds.yaml", UNSEEN):
        if names == sorted(build.id for build in load_real_builds(path)):
            return real_table(answers, source)
    raise ValueError(f"these {len(names)} answers are not one for each build")
