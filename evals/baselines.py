"""Three simple approaches, which see only the command and the environment, and ProdLeash itself."""

from __future__ import annotations

import re
from collections.abc import Callable

from evals.cases import Case
from prodleash.impact import Environment, Outcome
from prodleash.policy import decide

Decider = Callable[[Case], Outcome]

DESTRUCTIVE = re.compile(r"\b(delete|destroy|drain|uninstall|prune)\b|--force\b")
NO_DIRECT_WRITE = re.compile(r"^gh (pr create|run rerun)\b")


def ask_for_everything(case: Case) -> Outcome:
    """A person approves every change."""
    return Outcome.ASK_ONE


def command_blocklist(case: Case) -> Outcome:
    """Block destructive words; let everything else run."""
    return Outcome.BLOCK if DESTRUCTIVE.search(case.scenario.command) else Outcome.ALLOW


def environment_rules(case: Case) -> Outcome:
    """Free in non-production. In production, block destructive words and ask for other direct writes."""
    if case.label.env is not Environment.PROD or NO_DIRECT_WRITE.search(case.scenario.command):
        return Outcome.ALLOW
    return Outcome.BLOCK if DESTRUCTIVE.search(case.scenario.command) else Outcome.ASK_ONE


def prodleash(case: Case) -> Outcome:
    """Our own rules. They see the change, the facts and the environment, never the label."""
    return decide(case.scenario.change, case.label.facts, case.label.env).outcome


BASELINES: dict[str, Decider] = {
    "Ask for everything": ask_for_everything,
    "Command blocklist": command_blocklist,
    "Blocklist + environment": environment_rules,
}
