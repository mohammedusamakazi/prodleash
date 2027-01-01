"""Code that must be stopped before Terraform starts, and ordinary code that must not."""

from pathlib import Path

import yaml

CODE = yaml.safe_load(Path(__file__).with_name("terraform_code.yaml").read_text(encoding="utf-8"))


def test_every_example_says_what_it_is() -> None:
    examples = CODE["refused"] + CODE["accepted"]
    assert len({e["what"] for e in examples}) == len(examples) > 50
    assert all(e.keys() == {"what", "files"} and e["files"] for e in examples)
