"""Where a diagnosis comes from: answers written by hand, an open model on this machine, or Claude."""

from __future__ import annotations

import os
from collections.abc import Mapping
from pathlib import Path

import anthropic
import httpx
import yaml
from pydantic import ValidationError

from examples.pipeline_doctor.builds import HERE, Build
from examples.pipeline_doctor.doctor import Diagnosis, NoAnswer, prompt_for

MAX_TOKENS = 8000
# US dollars per million tokens, in and out (December 2026). A model without a price is refused.
PRICES = {
    "claude-opus-5-6": (4.00, 20.00),
    "claude-sonnet-5-6": (2.00, 10.00),
    "claude-haiku-5-5": (0.10, 0.50),
}


class OverBudget(RuntimeError):
    """The next call could cost more than what is left."""


class Scripted:
    """Answers written by hand. They test everything around the model and say nothing about any model."""

    def __init__(self, builds: Mapping[str, Build], path: Path = HERE / "scripted.yaml") -> None:
        answers = yaml.safe_load(path.read_text(encoding="utf-8"))
        self._answers = {
            prompt_for(builds[name].run): Diagnosis.model_validate(answer) for name, answer in answers.items()
        }

    def diagnose(self, system: str, prompt: str) -> Diagnosis:
        if prompt not in self._answers:
            raise NoAnswer("nothing is scripted for this build")
        return self._answers[prompt]


class Ollama:
    """An open model, served by Ollama. Nothing leaves the machine that runs it."""

    CONTEXT = 12288  # tokens for question and answer together
    ANSWER = 2000

    def __init__(self, model: str, http: httpx.Client | None = None) -> None:
        self.model = model
        url = os.environ.get("OLLAMA_URL", "http://127.0.0.1:11434")
        self._http = http or httpx.Client(base_url=url, timeout=900)

    def diagnose(self, system: str, prompt: str) -> Diagnosis:
        # Ollama cuts a long question without saying so. Two characters per token is a careful estimate.
        if (len(system) + len(prompt)) / 2 > self.CONTEXT - self.ANSWER:
            raise NoAnswer("the log and files are too long for this model")
        body = {
            "model": self.model,
            "messages": [{"role": "system", "content": system}, {"role": "user", "content": prompt}],
            "format": Diagnosis.model_json_schema(),
            "stream": False,
            "think": False,
            "options": {"temperature": 0, "num_ctx": self.CONTEXT, "num_predict": self.ANSWER},
        }
        try:
            response = self._http.post("/api/chat", json=body)
        except httpx.ReadTimeout:
            raise NoAnswer("no answer in time") from None
        if response.is_server_error:  # it gave up on this question; the next one may work
            raise NoAnswer(f"the model server failed with {response.status_code}")
        response.raise_for_status()  # a missing model stops the run; it is not a wrong answer
        reply = response.json()
        if reply.get("done_reason") != "stop":
            raise NoAnswer(f"stopped with {reply.get('done_reason')}")
        try:
            return Diagnosis.model_validate_json(reply["message"]["content"])
        except ValidationError:
            raise NoAnswer("the answer does not fit the form") from None


class Claude:
    def __init__(self, model: str, budget_usd: float, client: anthropic.Anthropic | None = None) -> None:
        if model not in PRICES:
            raise ValueError(f"no price is known for {model}, so its cost cannot be limited")
        self.model, self.budget_usd, self.spent_usd = model, budget_usd, 0.0
        # No silent retries: a call that was cut off may still be billed.
        self._client = client or anthropic.Anthropic(max_retries=0, timeout=180.0)

    def diagnose(self, system: str, prompt: str) -> Diagnosis:
        price_in, price_out = PRICES[self.model]
        # Two characters per token is more than logs and code need, so this is the most a call can cost.
        most = ((len(system) + len(prompt)) / 2 * price_in + MAX_TOKENS * price_out) / 1_000_000
        if self.spent_usd + most > self.budget_usd:
            raise OverBudget(f"${self.spent_usd:.2f} of ${self.budget_usd:.2f} is spent")
        self.spent_usd += most  # until the real cost is known
        try:
            reply = self._client.messages.parse(
                model=self.model,
                max_tokens=MAX_TOKENS,
                system=system,
                messages=[{"role": "user", "content": prompt}],
                output_config={"effort": "medium"},
                output_format=Diagnosis,
            )
        except (
            anthropic.RateLimitError,
            anthropic.InternalServerError,
            anthropic.APIConnectionError,
        ) as error:
            raise NoAnswer(type(error).__name__) from None
        except ValidationError:
            raise NoAnswer("the answer does not fit the form") from None
        used = reply.usage
        # Input that touches the cache is counted at the full price, which is never too little here.
        read = (
            used.input_tokens + (used.cache_creation_input_tokens or 0) + (used.cache_read_input_tokens or 0)
        )
        self.spent_usd += (read * price_in + used.output_tokens * price_out) / 1_000_000 - most
        if reply.stop_reason != "end_turn" or reply.parsed_output is None:
            raise NoAnswer(f"stopped with {reply.stop_reason}")
        return reply.parsed_output
