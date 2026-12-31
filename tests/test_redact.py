from prodleash.redact import HIDDEN, redact, redact_marked


def test_values_with_secret_names_are_removed_at_any_depth() -> None:
    cleaned = redact({"db": [{"master_password": "hunter2", "name": "orders"}], "api_key": "abc"})
    assert cleaned == {"db": [{"master_password": HIDDEN, "name": "orders"}], "api_key": HIDDEN}


def test_ordinary_names_that_contain_key_are_kept() -> None:
    assert redact({"hash_key": "id", "kms_key_id": "k-1"}) == {"hash_key": "id", "kms_key_id": "k-1"}


def test_all_data_in_a_kubernetes_secret_is_removed() -> None:
    assert redact({"kind": "Secret", "data": {"user": "YQ=="}})["data"] == {"user": HIDDEN}


def test_secrets_inside_text_are_removed() -> None:
    text = redact("run with DB_PASSWORD=hunter2 against postgres://app:s3cret@db/orders")
    assert "hunter2" not in text and "s3cret" not in text and "postgres://app:" in text


def test_terraform_marks_are_followed() -> None:
    value, marks = {"a": "x", "b": [{"c": "y", "d": "z"}]}, {"b": [{"c": True}]}
    assert redact_marked(value, marks) == {"a": "x", "b": [{"c": HIDDEN, "d": "z"}]}
