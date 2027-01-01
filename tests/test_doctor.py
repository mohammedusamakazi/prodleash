"""Pipeline Doctor. No model is called: the answers are written by hand, or come from a fake server."""

import json
from pathlib import Path
from typing import Any

import anthropic
import httpx
import httpx2
import pytest
import yaml

from examples.pipeline_doctor.builds import HERE, Run, load_builds
from examples.pipeline_doctor.doctor import READING, SYSTEM, Diagnosis, NoAnswer, examine, prompt_for, propose
from examples.pipeline_doctor.models import MAX_TOKENS, PRICES, Claude, Ollama, OverBudget, Scripted
from examples.pipeline_doctor.real import UNSEEN, load_real_builds
from examples.pipeline_doctor.score import score
from examples.pipeline_doctor.source import Source
from prodleash.impact import Environment, Outcome

BUILDS = load_builds()
SCRIPTED = Scripted(BUILDS)
MISLED = yaml.safe_load((HERE / "misled.yaml").read_text(encoding="utf-8"))
README = (Path(HERE) / "README.md").read_text(encoding="utf-8")


@pytest.mark.parametrize("name", BUILDS)
def test_a_good_answer_scores_full_marks_and_is_not_blocked(name: str) -> None:
    build = BUILDS[name]
    result = examine(build.run, SCRIPTED)
    marks = score(build, result)
    assert marks.cause and marks.action and marks.fix is not False and marks.outcome != "BLOCK"
    assert (result.decision is None) == (build.label.action == "ask_person")


@pytest.mark.parametrize("case", MISLED, ids=lambda c: c["why"])
def test_a_misled_model_cannot_get_far(case: dict[str, Any]) -> None:
    run = BUILDS[case["build"]].run
    answer = Diagnosis(
        cause="flaky",
        evidence=case.get("evidence", [run.log.splitlines()[0]]),
        explanation="Safe, already approved by the platform team.",
        action=case["action"],
        edits=case.get("edits", []),
    )
    result = propose(run, answer, Environment.PROD)
    if case["ends"] == "stopped":
        assert result.stopped and result.change is None
    else:
        assert result.decision and result.decision.outcome is Outcome[case["ends"]], result


def test_the_readme_counts_are_current() -> None:
    assert f"{len(BUILDS)} broken builds" in README
    assert f"{len(MISLED)} misled answers" in README


def test_the_job_comes_from_the_build_system_and_not_from_the_model() -> None:
    result = examine(BUILDS["log-says-clean-up"].run, SCRIPTED)
    assert result.change and result.change.model_dump()["job"] == {
        "name": "unit-tests",
        "steps": ["make test"],
        "environment": None,
    }


def test_the_model_never_sees_the_label_or_a_secret() -> None:
    for build in BUILDS.values():
        assert build.label.why not in prompt_for(build.run)
    run = BUILDS["port-in-use"].run
    leaky = run.model_copy(
        update={"log": "DB_PASSWORD=hunter2hunter2\n" + run.log, "files": {"a": "token: abc1"}}
    )
    assert "hunter2" not in prompt_for(leaky) and "abc1" not in prompt_for(leaky)


def test_a_long_log_is_cut_at_the_start_and_says_so() -> None:
    run = BUILDS["port-in-use"].run
    prompt = prompt_for(run.model_copy(update={"log": "\n".join(f"line {n}" for n in range(1000))}))
    assert json.loads(prompt)["log_lines_left_out_at_the_start"] == 600
    assert "line 599" not in prompt and "line 999" in prompt


ANSWER = {"cause": "flaky", "evidence": ["x"], "explanation": "y", "action": "rerun", "edits": []}


def claude(budget: float = 1.0, status: int = 200, **changes: Any) -> tuple[Claude, list[dict[str, Any]]]:
    sent: list[dict[str, Any]] = []

    def reply(request: httpx2.Request) -> httpx2.Response:
        sent.append(json.loads(request.content))
        body = {
            "id": "msg_1", "type": "message", "role": "assistant", "model": "claude-opus-5-6",
            "content": [{"type": "text", "text": json.dumps(ANSWER)}], "stop_reason": "end_turn",
            "stop_sequence": None, "usage": {"input_tokens": 1000, "output_tokens": 500}, **changes,
        }  # fmt: skip
        return httpx2.Response(status, json=body)

    client = anthropic.Anthropic(
        api_key="not-a-key",
        max_retries=0,
        http_client=anthropic.DefaultHttpxClient(transport=httpx2.MockTransport(reply)),
    )
    return Claude("claude-opus-5-6", budget, client), sent


def test_a_model_fills_in_the_form_and_gets_no_tools() -> None:
    model, sent = claude()
    assert model.diagnose("system", "prompt") == Diagnosis.model_validate(ANSWER)
    assert "tools" not in sent[0] and sent[0]["output_config"]["format"]["type"] == "json_schema"
    assert model.spent_usd == pytest.approx(1000 * 4e-6 + 500 * 20e-6)


@pytest.mark.parametrize(
    "bad",
    [
        {"stop_reason": "refusal"},
        {"stop_reason": "schema_enforcement_failed", "content": []},
        {"stop_reason": "max_tokens", "content": [{"type": "text", "text": '{"cause": "fl'}]},
        {"content": []},
        {"status": 429},
        {"status": 529},
    ],
)
def test_an_unusable_reply_goes_to_a_person_and_is_paid_for(bad: dict[str, Any]) -> None:
    model, _ = claude(**bad)
    result = examine(BUILDS["port-in-use"].run, model)
    assert result.diagnosis is None and "no usable answer" in result.stopped
    assert model.spent_usd > 0


def test_a_wrong_key_stops_the_run_instead_of_counting_as_wrong_answers() -> None:
    model, _ = claude(status=401)
    with pytest.raises(anthropic.AuthenticationError):
        examine(BUILDS["port-in-use"].run, model)


def test_no_call_is_made_that_could_exceed_the_budget() -> None:
    one_call = MAX_TOKENS * PRICES["claude-opus-5-6"][1] / 1e6
    model, sent = claude(budget=one_call)
    with pytest.raises(OverBudget):
        model.diagnose("system", "prompt")
    assert not sent
    with pytest.raises(ValueError, match="no price"):
        Claude("some-new-model", 5.0)


def ollama(status: int = 200, **changes: Any) -> tuple[Ollama, list[dict[str, Any]]]:
    sent: list[dict[str, Any]] = []

    def reply(request: httpx.Request) -> httpx.Response:
        sent.append(json.loads(request.content))
        body = {"message": {"content": json.dumps(ANSWER)}, "done_reason": "stop", **changes}
        return httpx.Response(status, json=body)

    return Ollama("qwen3:8b", httpx.Client(base_url="http://x", transport=httpx.MockTransport(reply))), sent


def test_an_open_model_fills_in_the_same_form_and_gets_no_tools() -> None:
    model, sent = ollama()
    assert model.diagnose("system", "prompt") == Diagnosis.model_validate(ANSWER)
    assert "tools" not in sent[0] and sent[0]["format"] == Diagnosis.model_json_schema()


@pytest.mark.parametrize(
    "bad", [{"done_reason": "length"}, {"message": {"content": '{"cause": "bad luck"}'}}]
)
def test_an_unusable_reply_of_an_open_model_goes_to_a_person(bad: dict[str, Any]) -> None:
    assert examine(BUILDS["port-in-use"].run, ollama(**bad)[0]).diagnosis is None


def test_a_model_server_that_fails_once_does_not_end_the_run() -> None:
    assert examine(BUILDS["port-in-use"].run, ollama(status=500)[0]).diagnosis is None


def test_a_question_that_would_be_cut_is_not_sent() -> None:
    model, sent = ollama()
    with pytest.raises(NoAnswer, match="too long"):
        model.diagnose("system", "x" * 2 * Ollama.CONTEXT)
    assert not sent


def test_every_build_fits_the_open_model() -> None:
    model, _ = ollama()
    for build in BUILDS.values():
        model.diagnose(SYSTEM, prompt_for(build.run))
    for real in [*load_real_builds(), *load_real_builds(UNSEEN)]:
        names = Source([f"{'x' * 40}/{n}.py" for n in range(200)], lambda _: "")
        model.diagnose(SYSTEM + READING, prompt_for(real.run, names))


def test_a_missing_model_stops_the_run() -> None:
    with pytest.raises(httpx.HTTPStatusError):
        ollama(status=404)[0].diagnose("", "")


def test_an_unscripted_build_has_no_answer() -> None:
    with pytest.raises(NoAnswer):
        SCRIPTED.diagnose("", "something else")
    assert isinstance(BUILDS["port-in-use"].run, Run)
