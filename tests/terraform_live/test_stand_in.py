"""What ProdLeash relies on, shown with OpenTofu, Terraform, the real AWS provider, and moto."""

from __future__ import annotations

from pathlib import Path

import pytest

from tests.terraform_live.cloud import URL, Folder, Keys, aws, database, start

pytestmark = pytest.mark.skipif(not URL, reason="needs a stand-in for AWS")
DATABASE = "aws_db_instance.orders"


@pytest.fixture(params=["tofu", "terraform"])
def shop(request: pytest.FixtureRequest, tmp_path: Path) -> tuple[Folder, Keys, Keys]:
    writer, reader = start()
    folder = Folder(tmp_path / "shop", request.param)
    folder.init(writer)
    assert folder.plan(writer) == {DATABASE: ["create"], "aws_cloudwatch_log_group.orders": ["create"]}
    done = folder.apply(writer)
    assert done.returncode == 0, done.stderr
    assert folder.plan(writer) == {}, "nothing is left to change"
    return folder, writer, reader


def test_a_larger_server_is_an_update(shop: tuple[Folder, Keys, Keys]) -> None:
    folder, writer, _ = shop
    folder.edit("db.t3.medium", "db.t3.large")
    assert folder.plan(writer) == {DATABASE: ["update"]}
    assert folder.apply(writer).returncode == 0
    assert database(writer)["DBInstanceClass"] == "db.t3.large" and folder.plan(writer) == {}


def test_a_new_name_in_the_code_deletes_the_database(shop: tuple[Folder, Keys, Keys]) -> None:
    folder, writer, _ = shop
    folder.edit('"aws_db_instance" "orders"', '"aws_db_instance" "orders_db"')
    assert folder.plan(writer) == {DATABASE: ["delete"], "aws_db_instance.orders_db": ["create"]}


def test_a_new_name_in_the_cloud_is_not_harmless_either(shop: tuple[Folder, Keys, Keys]) -> None:
    folder, writer, _ = shop
    folder.edit('identifier                  = "orders"', 'identifier                  = "orders-main"')
    assert folder.plan(writer) in ({DATABASE: ["update"]}, {DATABASE: ["delete", "create"]})


def test_read_only_access_can_plan_but_not_apply(shop: tuple[Folder, Keys, Keys]) -> None:
    folder, writer, reader = shop
    folder.edit("db.t3.medium", "db.t3.large")
    folder.init(reader)
    assert folder.plan(reader, lock=False) == {DATABASE: ["update"]}
    assert folder.apply(reader).returncode != 0
    with pytest.raises(RuntimeError, match="AccessDenied|not authorized"):
        aws(reader, "rds", "delete-db-instance", "--db-instance-identifier=orders", "--skip-final-snapshot")
    assert database(writer)["DBInstanceClass"] == "db.t3.medium"


def test_an_old_plan_is_not_applied(shop: tuple[Folder, Keys, Keys], tmp_path: Path) -> None:
    folder, writer, _ = shop
    folder.edit("db.t3.medium", "db.t3.large")
    folder.plan(writer)
    other = Folder(tmp_path / "other", folder.tool)
    other.edit("= 90", "= 120")
    other.init(writer)
    other.plan(writer)
    assert other.apply(writer).returncode == 0
    done = folder.apply(writer)
    assert done.returncode != 0 and "stale" in done.stderr
    assert database(writer)["DBInstanceClass"] == "db.t3.medium"


def test_a_change_made_by_hand_shows_up(shop: tuple[Folder, Keys, Keys]) -> None:
    folder, writer, _ = shop
    aws(writer, "rds", "modify-db-instance", "--db-instance-identifier=orders", "--allocated-storage=200",
        "--apply-immediately")  # fmt: skip
    assert folder.plan(writer) == {DATABASE: ["update"]}
