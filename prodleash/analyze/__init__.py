"""Works out the impact class of a change. Same input, same answer: no model, no randomness."""

from __future__ import annotations

from prodleash.analyze import kubernetes, pipelines, terraform
from prodleash.analyze.findings import Assessment
from prodleash.change import Change, Facts, KubernetesChange, OpenPullRequest, RerunJob, TerraformChange


def assess(change: Change, facts: Facts) -> Assessment:
    match change:
        case TerraformChange():
            return Assessment.of(terraform.findings(change, facts))
        case KubernetesChange():
            return Assessment.of(kubernetes.findings(change, facts))
        case RerunJob() | OpenPullRequest():
            return Assessment.of(pipelines.findings(change, facts))
