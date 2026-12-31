"""These tests need the demo cluster (deploy/kind/up.sh). They are skipped without it."""

import os
from pathlib import Path

import pytest


def pytest_collection_modifyitems(items: list[pytest.Item]) -> None:
    if "PRODLEASH_KUBE_URL" in os.environ:
        return
    here = Path(__file__).parent
    for item in items:
        if here in item.path.parents:
            item.add_marker(pytest.mark.skip(reason="needs the demo cluster"))
