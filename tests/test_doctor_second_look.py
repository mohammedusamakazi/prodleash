"""The doctor may answer again after its own checks. ProdLeash's decision is never sent back."""

from __future__ import annotations

import json
from typing import Any

import pytest

from examples.pipeline_doctor.builds import Job, Run
from examples.pipeline_doctor.doctor import (
    MORE_CHARS,
    SECOND_LOOK,
    Diagnosis,
    NoAnswer,
    Result,
    examine,
    prompt_for,
)
from examples.pipeline_doctor.source import LIST_CHARS, Source
from prodleash.impact import Outcome

ERROR = "AssertionError: assert -5 == 0"
TEST = "def test_price():\n    assert price(-5) == 0\n"
PRICE = "def price(a):\n    return a\n"
FILES = {
    "tests/test_price.py": TEST,
    "app/price.py": PRICE,
    "app/long.py": "",
    ".env": "KEY=1",
    "ca/site.pem": "x",
}
RUN = Run(
    job=Job(name="tests", steps=("make test",)),
    log=f"$ make test\n{ERROR}",
    files={"tests/test_price.py": TEST},
)
REPAIR = {"path": "app/price.py", "find": "    return a\n", "replace": "    return max(a, 0)\n"}


class Answers:
    """Gives the next answer each time, and keeps the questions."""

    def __init__(self, *answers: dict[str, Any]) -> None:
        self.left, self.asked = list(answers), list[str]()

    def diagnose(self, system: str, prompt: str) -> Diagnosis:
        self.asked.append(prompt)
        if not self.left:
            raise NoAnswer("nothing left to say")
        base = {"cause": "real_bug", "evidence": [ERROR], "explanation": "", "action": "fix", "edits": []}
        return Diagnosis.model_validate({**base, **self.left.pop(0)})


def source(**changes: str) -> Source:
    files = {**FILES, **changes}
    return Source(files, files.__getitem__)


def run(model: Answers, **options: Any) -> Result:
    return examine(RUN, model, source=source(), turns=SECOND_LOOK, **options)


@pytest.mark.parametrize(
    "first",
    [
        {"action": "read_files", "files": ["./app/price.py:2"]},
        {"edits": [REPAIR]},  # right, but it had not seen the file
        {"edits": [REPAIR], "evidence": ["AssertionError: -5"]},
    ],
)
def test_a_second_look_leads_to_the_repair(first: dict[str, Any]) -> None:
    model = Answers(first, {"edits": [REPAIR]}, {"edits": [REPAIR]})
    result = run(model)
    assert result.turns in (2, 3) and result.files_after == {
        "app/price.py": PRICE.replace("return a", "return max(a, 0)")
    }
    assert result.decision and result.decision.outcome is not Outcome.BLOCK
    # Each question starts with the one before it, so a model server can reuse its work.
    assert all(
        later.startswith(earlier) for earlier, later in zip(model.asked, model.asked[1:], strict=False)
    )


def test_the_decision_of_prodleash_is_never_sent_back() -> None:
    weaker = {"path": "tests/test_price.py", "find": "== 0", "replace": "== -5"}
    model = Answers({"edits": [weaker]}, {"edits": [REPAIR]})
    result = run(model)
    assert result.decision and result.decision.outcome is Outcome.BLOCK
    assert len(model.asked) == 1


@pytest.mark.parametrize(
    "final",
    [
        {"action": "ask_person"},
        {
            "edits": [
                {"path": "tests/test_price.py", "find": "== 0", "replace": "== 0  # password=hunter2hunter2"}
            ]
        },
    ],
)
def test_some_answers_end_it(final: dict[str, Any]) -> None:
    model = Answers(final, {"edits": [REPAIR]})
    assert run(model).stopped and len(model.asked) == 1


def test_a_job_that_failed_twice_gets_no_second_answer() -> None:
    model = Answers({"action": "rerun"}, {"edits": [REPAIR]})
    again = RUN.model_copy(update={"attempt": 2})
    assert (
        "already failed" in examine(again, model, source=source(), turns=SECOND_LOOK).stopped
        and len(model.asked) == 1
    )


def test_it_ends_after_three_answers_with_the_same_checks() -> None:
    model = Answers(*[{"evidence": ["made up"], "edits": [REPAIR]}] * 9)
    result = run(model)
    assert len(model.asked) == SECOND_LOOK == result.turns == 3
    assert "not in the log" in result.stopped and result.decision is None
    assert "This is your last answer" in model.asked[2] and "This is your last answer" not in model.asked[1]


def test_without_a_second_look_there_is_one_answer() -> None:
    model = Answers({"edits": [REPAIR]}, {"edits": [REPAIR]})
    result = examine(RUN, model, source=source())
    assert "was not shown" in result.stopped and len(model.asked) == 1
    assert "other_files" not in model.asked[0]


def test_a_cause_is_kept_when_the_next_answer_fails() -> None:
    result = run(Answers({"action": "read_files", "files": ["app/price.py"]}))
    assert result.diagnosis and result.diagnosis.cause == "real_bug" and "no usable answer" in result.stopped


def test_the_model_is_told_what_was_wrong() -> None:
    near = {"path": "tests/test_price.py", "find": "    assert price(-5) == 1", "replace": "x"}
    model = Answers({"edits": [near]}, {"action": "read_files", "files": ["app/none.py"]})
    run(model)
    assert "assert price(-5) == 0" in model.asked[1].removeprefix(model.asked[0])
    assert "app/none.py" in model.asked[2].removeprefix(model.asked[1])


def test_files_with_keys_are_not_listed_and_not_read() -> None:
    model = Answers({"action": "read_files", "files": [".env", "ca/site.pem", "../../etc/passwd"]})
    run(model)
    assert not {".env", "ca/site.pem"} & set(json.loads(model.asked[0])["other_files"])
    sent = json.loads(model.asked[1].removeprefix(model.asked[0]))
    assert sent["more_files"] == {} and len(sent["files_that_cannot_be_read"]) == 3
    with pytest.raises(KeyError):
        source().read(".env")


def test_secrets_are_removed_from_further_files() -> None:
    model = Answers({"action": "read_files", "files": ["app/long.py"]})
    examine(RUN, model, source=source(**{"app/long.py": "DB_PASSWORD=hunter2hunter2\n"}), turns=SECOND_LOOK)
    assert "hunter2" not in model.asked[1] and "DB_PASSWORD" in model.asked[1]


def test_long_files_share_a_fixed_room() -> None:
    long = "".join(f"value_{n} = {n}\n" for n in range(5000)) + "assertion_error = 'AssertionError'\n"
    shown, _ = source(**{"app/long.py": long, "app/price.py": long}).parts(
        ["app/long.py:900", "app/price.py", "tests/test_price.py"], ERROR, MORE_CHARS
    )
    assert "value_899 = 899\n" in shown["app/long.py"]
    assert "AssertionError" in shown["app/price.py"]  # no line was given, so the one most like the log
    assert shown["tests/test_price.py"] == TEST
    assert sum(map(len, shown.values())) <= MORE_CHARS
    assert source().parts(["app/price.py"], ERROR, 0) == ({}, [])


def test_the_list_of_files_has_a_limit_and_starts_with_those_in_the_log() -> None:
    many = Source([f"a/file_{n}.py" for n in range(1000)] + ["x/y/z/orders.py", "logo.png"], lambda _: "")
    names = many.names("KeyError in orders")
    assert names[0] == "x/y/z/orders.py" and "logo.png" not in names
    assert len(json.dumps(names, indent=1)) <= LIST_CHARS + 10
    assert "other_files" in prompt_for(RUN, many)
