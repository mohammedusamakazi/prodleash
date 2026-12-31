import json

from prodleash.analyze.access import networks_widened, policy_widened, role_widened


def policy(action: object, resource: object = "*", **extra: object) -> str:
    return json.dumps({"Statement": [{"Effect": "Allow", "Action": action, "Resource": resource, **extra}]})


def test_networks() -> None:
    assert networks_widened(["10.0.0.0/8"], ["0.0.0.0/0"])
    assert networks_widened([], ["::/0"])
    assert networks_widened(["10.0.0.0/8"], ["not-a-network"])
    assert not networks_widened(["10.0.0.0/8"], ["10.0.4.0/24"])
    assert not networks_widened(None, None)


def test_policies() -> None:
    assert policy_widened(policy("s3:GetObject"), policy("s3:*"))
    assert policy_widened(policy("s3:GetObject", "arn:a"), policy("s3:GetObject", "arn:b"))
    assert not policy_widened(policy("s3:*"), policy(["s3:GetObject", "s3:PutObject"]))


def test_a_policy_that_cannot_be_compared_counts_as_wider() -> None:
    assert policy_widened(policy("s3:*"), policy("s3:GetObject", Condition={"Bool": {}}))
    assert policy_widened("{", policy("s3:GetObject"))


def test_roles() -> None:
    def rule(resources: list[str], verbs: list[str]) -> dict:
        return {"apiGroups": [""], "resources": resources, "verbs": verbs}

    assert role_widened([rule(["pods"], ["get"])], [rule(["pods", "secrets"], ["get"])])
    assert role_widened([rule(["pods"], ["get"])], [rule(["pods"], ["*"])])
    assert not role_widened([rule(["*"], ["*"])], [rule(["pods"], ["get"])])
