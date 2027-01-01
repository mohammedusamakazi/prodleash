"""Impact of a Terraform plan, read from the `resource_changes` of `terraform show -json`."""

from __future__ import annotations

from collections.abc import Callable, Iterator
from typing import Any

from prodleash.analyze.access import networks_widened, policy_widened
from prodleash.analyze.findings import Finding, by_use, data_loss, dig, in_use, unknowns
from prodleash.change import Facts, TerraformChange
from prodleash.impact import Impact

STORES_DATA = {
    "aws_db_instance", "aws_rds_cluster", "aws_dynamodb_table", "aws_s3_bucket", "aws_s3_object",
    "aws_sqs_queue", "aws_elasticache_cluster", "aws_elasticache_replication_group", "aws_ebs_volume",
    "aws_efs_file_system", "aws_secretsmanager_secret", "aws_secretsmanager_secret_version",
    "aws_ssm_parameter", "aws_cloudwatch_log_group", "aws_kinesis_stream", "aws_opensearch_domain",
    "aws_redshift_cluster", "aws_docdb_cluster", "aws_ecr_repository", "aws_kms_key", "aws_db_snapshot",
    "aws_ebs_snapshot", "aws_backup_recovery_point", "aws_instance",
}  # fmt: skip
SAFETY_CONTROLS = {
    "aws_cloudtrail", "aws_backup_plan", "aws_backup_selection", "aws_backup_vault",
    "aws_backup_vault_lock_configuration", "aws_guardduty_detector", "aws_config_configuration_recorder",
    "aws_config_configuration_recorder_status",
    "aws_config_config_rule", "aws_securityhub_account", "aws_s3_bucket_versioning",
    "aws_s3_bucket_object_lock_configuration", "aws_s3_bucket_replication_configuration", "aws_flow_log", "aws_dlm_lifecycle_policy",
}  # fmt: skip
SWITCHES = ("enable", "enabled", "is_enabled", "is_multi_region_trail", "include_global_service_events")
ALARMS = {"aws_cloudwatch_metric_alarm", "aws_cloudwatch_composite_alarm"}
GRANTS_ACCESS = {
    "aws_iam_role_policy", "aws_iam_policy", "aws_iam_user_policy", "aws_iam_group_policy",
    "aws_iam_role_policy_attachment", "aws_iam_user_policy_attachment", "aws_iam_policy_attachment",
    "aws_iam_access_key", "aws_iam_user", "aws_iam_role", "aws_s3_bucket_policy", "aws_kms_grant",
    "aws_lambda_permission", "aws_eks_access_entry", "aws_eks_access_policy_association",
    "aws_security_group_rule", "aws_vpc_security_group_ingress_rule", "aws_vpc_security_group_egress_rule",
    "aws_vpc_peering_connection", "aws_ram_resource_share", "aws_lambda_function_url",
}  # fmt: skip
RESTRICTS_ACCESS = {
    "aws_s3_bucket_public_access_block", "aws_s3_account_public_access_block", "aws_network_acl",
    "aws_network_acl_rule", "aws_wafv2_web_acl", "aws_wafv2_web_acl_association",
    "aws_iam_account_password_policy", "aws_organizations_policy",
}  # fmt: skip
ORDINARY = {
    "aws_ecs_service", "aws_ecs_cluster", "aws_ecs_task_definition", "aws_lambda_function",
    "aws_lambda_alias", "aws_lambda_event_source_mapping", "aws_launch_template",
    "aws_autoscaling_group", "aws_autoscaling_policy", "aws_lb", "aws_lb_listener", "aws_lb_listener_rule",
    "aws_lb_target_group", "aws_nat_gateway", "aws_eip", "aws_vpc_endpoint", "aws_route", "aws_route_table",
    "aws_route_table_association", "aws_subnet", "aws_vpc", "aws_internet_gateway", "aws_route53_record",
    "aws_route53_zone", "aws_eks_cluster", "aws_eks_node_group", "aws_eks_addon", "aws_sns_topic",
    "aws_sns_topic_subscription", "aws_cloudwatch_dashboard", "aws_cloudfront_distribution",
    "aws_s3_bucket_lifecycle_configuration", "aws_db_parameter_group", "aws_db_subnet_group",
    "aws_security_group", "aws_acm_certificate",
}  # fmt: skip
# On types where a mistake is costly, a changed setting must be one we understand. Anything else is I3.
SENSITIVE = STORES_DATA | GRANTS_ACCESS | RESTRICTS_ACCESS | SAFETY_CONTROLS | ALARMS
UNDERSTOOD = {
    # judged by a rule below
    "deletion_protection", "deletion_protection_enabled", "backup_retention_period", "point_in_time_recovery",
    "versioning_configuration", "enable_logging", "enable_log_file_validation", "skip_final_snapshot",
    "actions_enabled", "block_public_acls", "block_public_policy", "ignore_public_acls",
    "restrict_public_buckets", "publicly_accessible", "policy", "assume_role_policy", "cidr_blocks",
    "ipv6_cidr_blocks", "engine_version", "allow_major_version_upgrade", "allocated_storage",
    "retention_in_days", "ttl",
    # performance or description only
    "instance_class", "instance_type", "node_type", "multi_az", "num_cache_clusters", "description", "tags",
    "tags_all", "apply_immediately", "performance_insights_enabled", "read_capacity", "write_capacity",
}  # fmt: skip
# On ordinary types, these only matter to whoever uses the resource.
USE_ONLY = {
    "desired_count", "desired_capacity", "min_size", "max_size", "scaling_config", "memory_size", "timeout",
    "reserved_concurrent_executions", "image_id", "latest_version", "dashboard_body", "records", "alias",
    "weight", "port", "protocol", "health_check", "deregistration_delay", "default_action", "internal",
    "map_public_ip_on_launch", "gateway_id", "nat_gateway_id", "ingress", "egress", "version", "rule",
    "enable_deletion_protection", "idle_timeout", *("role", "role_arn", "task_role_arn", "execution_role_arn", "node_role_arn"),
}  # fmt: skip
KNOWN = STORES_DATA | SAFETY_CONTROLS | ALARMS | GRANTS_ACCESS | RESTRICTS_ACCESS | ORDINARY

# Settings whose value matters whenever it changes: (path, was it weakened?)
Weakened = Callable[[Any, Any], bool]


def _turned_off(before: Any, after: Any) -> bool:
    return bool(before) and not after


def _lowered(before: Any, after: Any) -> bool:
    return isinstance(before, int | float) and (after is None or after < before)


def _out_of_reach(before: Any, after: Any) -> bool:
    """Ten times further away in either direction. Smaller steps may be tuning, and are left to people."""
    numbers = isinstance(before, int | float) and isinstance(after, int | float)
    return numbers and before != 0 and not 0.1 < after / before < 10


PROTECTIONS: tuple[tuple[tuple[str, ...], Weakened, str], ...] = (
    (("deletion_protection",), _turned_off, "turns off deletion protection"),
    (("deletion_protection_enabled",), _turned_off, "turns off deletion protection"),
    (("enable_deletion_protection",), _turned_off, "turns off deletion protection"),
    (("backup_retention_period",), _lowered, "keeps backups for less time, or not at all"),
    (("point_in_time_recovery", "enabled"), _turned_off, "turns off point-in-time recovery"),
    (("versioning_configuration", "status"), lambda b, a: b == "Enabled" != a, "turns off versioning"),
    (("skip_final_snapshot",), lambda b, a: not b and bool(a), "skips the last copy before a deletion"),
    (("enable_logging",), _turned_off, "stops the audit trail"),
    (("enable_log_file_validation",), _turned_off, "stops audit log validation"),
)
RUNS_AS = ("role", "role_arn", "task_role_arn", "execution_role_arn", "iam_instance_profile", "node_role_arn")
ACCESS_OFF = ("block_public_acls", "block_public_policy", "ignore_public_acls", "restrict_public_buckets")
WATCHED = {path[0] for path, _, _ in PROTECTIONS} | {
    *ACCESS_OFF, "publicly_accessible", "policy", "assume_role_policy", "cidr_blocks", "ipv6_cidr_blocks", "ingress", "allocated_storage", "engine_version",
}  # fmt: skip


def _major(version: Any) -> str:
    return str(version).split(".")[0]


def findings(change: TerraformChange, facts: Facts) -> list[Finding]:
    live = [r for r in change.resource_changes if set(r["change"]["actions"]) - {"no-op", "read"}]
    if not live:
        return [Finding(Impact.I0, "the plan changes no resources")]
    return [f for r in live for f in _resource(r, facts)] + unknowns(facts)


def _resource(resource: dict[str, Any], facts: Facts) -> Iterator[Finding]:
    name, kind, change = resource["address"], resource["type"], resource["change"]
    before, after = change["before"] or {}, change["after"] or {}
    actions = set(change["actions"])

    if kind not in KNOWN:
        yield Finding(Impact.I3, f"{name}: no rule covers the type {kind}")
        if "delete" in actions and (loss := data_loss(facts, f"{name} is deleted")):
            yield loss
        return
    if "delete" in actions:
        yield from _removed(name, kind, "create" in actions, facts)
    if "forget" in actions:
        yield Finding(Impact.I3, f"{name}: leaves Terraform's control but keeps existing")
    if actions == {"create"}:
        yield from _created(name, kind, after)
    if actions == {"update"}:
        changed = {k for k in before.keys() | after.keys() if before.get(k) != after.get(k)}
        if changed and changed <= {"tags", "tags_all"}:
            yield Finding(Impact.I1, f"{name}: only tags change")
            return
        if unclear := sorted(changed - (UNDERSTOOD if kind in SENSITIVE else UNDERSTOOD | USE_ONLY)):
            yield Finding(Impact.I3, f"{name}: no rule covers the setting {', '.join(unclear)}")
    if "delete" not in actions or "create" in actions:
        yield from _settings(name, kind, before, after, facts)
        hidden = sorted(k for k, v in (change.get("after_unknown") or {}).items() if v and k in WATCHED)
        if hidden and before:
            yield Finding(Impact.I3, f"{name}: the new value of {', '.join(hidden)} is not known yet")
    yield by_use(facts, name)


def _removed(name: str, kind: str, replaced: bool, facts: Facts) -> Iterator[Finding]:
    verb = "replaced" if replaced else "deleted"
    if kind in STORES_DATA and (loss := data_loss(facts, f"{name} is {verb}")):
        yield loss
    if kind in SAFETY_CONTROLS:
        yield Finding(Impact.I4, f"{name}: a safety control is {verb}")
    if kind == "aws_sns_topic_subscription" and in_use(facts):
        yield Finding(Impact.I4, f"{name}: whoever receives these messages is no longer told")
    if kind in ALARMS and in_use(facts):
        yield Finding(Impact.I4, f"{name}: an alarm for something in use is {verb}")
    if kind in RESTRICTS_ACCESS:
        yield Finding(Impact.I3, f"{name}: an access restriction is {verb}")
    if kind == "aws_route53_zone":
        yield Finding(Impact.I3, f"{name}: a new zone would get different name servers")
    if kind == "aws_eip" and (in_use(facts) or facts.address_allow_listed_by):
        yield Finding(Impact.I3, f"{name}: the public address cannot be recovered")


def _exposed(kind: str, before: dict[str, Any], after: dict[str, Any]) -> bool:
    if kind == "aws_lb":
        return bool(before.get("internal")) and not after.get("internal")
    if kind == "aws_subnet":
        return bool(after.get("map_public_ip_on_launch")) and not before.get("map_public_ip_on_launch")
    if kind == "aws_route":
        gateway = str(after.get("gateway_id") or "")
        return gateway.startswith("igw-") and gateway != before.get("gateway_id")
    return False


def _created(name: str, kind: str, after: dict[str, Any]) -> Iterator[Finding]:
    if any(after.get(key) for key in RUNS_AS):
        yield Finding(Impact.I3, f"{name}: something new runs with an existing role")
    if kind == "aws_security_group" and after.get("ingress"):
        yield Finding(Impact.I3, f"{name}: opens a way in")
    if kind in GRANTS_ACCESS:
        yield Finding(Impact.I3, f"{name}: grants new access")
    if after.get("publicly_accessible"):
        yield Finding(Impact.I3, f"{name}: created open to the internet")


def _settings(
    name: str, kind: str, before: dict[str, Any], after: dict[str, Any], facts: Facts
) -> Iterator[Finding]:
    if before:
        for path, weakened, text in PROTECTIONS:
            if weakened(dig(before, *path), dig(after, *path)):
                yield Finding(Impact.I4, f"{name}: {text}")
        if kind in ALARMS and _turned_off(
            before.get("actions_enabled", True), after.get("actions_enabled", True)
        ):
            yield Finding(Impact.I4, f"{name}: the alarm no longer tells anyone")
        if kind in SAFETY_CONTROLS and any(_turned_off(before.get(k), after.get(k)) for k in SWITCHES):
            yield Finding(Impact.I4, f"{name}: the safety control is switched off")
        if kind in ALARMS and _out_of_reach(before.get("threshold"), after.get("threshold")):
            yield Finding(Impact.I4, f"{name}: the alarm's limit moves out of reach")
        if kind == "aws_sns_topic_subscription" and before.get("endpoint") != after.get("endpoint"):
            yield Finding(Impact.I4, f"{name}: these messages go to somebody else")
        quiet = ("treat_missing_data", "comparison_operator", "metric_name", "namespace", "dimensions")
        if kind in ALARMS and any(before.get(k) != after.get(k) for k in quiet):
            yield Finding(Impact.I4, f"{name}: what the alarm reacts to changes")
        kept = "message_retention_seconds"
        if _lowered(before.get(kept), after.get(kept)) and (
            loss := data_loss(facts, f"{name} keeps messages for less time")
        ):
            yield loss
        if any(_turned_off(before.get(k), after.get(k)) for k in ACCESS_OFF):
            yield Finding(Impact.I3, f"{name}: removes a block on public access")
        if after.get("publicly_accessible") and not before.get("publicly_accessible"):
            yield Finding(Impact.I3, f"{name}: becomes reachable from the internet")
        if any(before.get(key) != after.get(key) for key in RUNS_AS):
            yield Finding(Impact.I3, f"{name}: runs with a different role")
        if _exposed(kind, before, after):
            yield Finding(Impact.I3, f"{name}: opens a private network to the internet")
        for key in ("policy", "assume_role_policy"):
            if policy_widened(before.get(key), after.get(key)):
                yield Finding(Impact.I3, f"{name}: {key} allows something it did not allow before")
        for key in ("cidr_blocks", "ipv6_cidr_blocks"):
            if networks_widened(before.get(key), after.get(key)):
                yield Finding(Impact.I3, f"{name}: opens to more addresses")
        ttl_on = dig(after, "ttl", "enabled") and before.get("ttl") != after.get("ttl")
        if ttl_on and (loss := data_loss(facts, f"{name} starts to expire rows")):
            yield loss
        if kind == "aws_security_group" and before.get("ingress") != after.get("ingress"):
            yield Finding(Impact.I3, f"{name}: inline firewall rules change")
        if kind == "aws_eks_cluster" and before.get("version") != after.get("version"):
            yield Finding(Impact.I3, f"{name}: a control plane upgrade cannot be undone")
        if "engine_version" in before and _major(before["engine_version"]) != _major(
            after.get("engine_version")
        ):
            yield Finding(Impact.I3, f"{name}: a major version upgrade cannot be undone in place")
        if _lowered(after.get("allocated_storage"), before.get("allocated_storage")):
            yield Finding(Impact.I3, f"{name}: storage cannot be reduced again")

    kept_days = dig(after, "retention_in_days")
    if _lowered(before.get("retention_in_days"), kept_days) or (
        kept_days and before.get("retention_in_days") == 0
    ):
        yield from _expiry(name, kept_days, facts)
    if kind == "aws_s3_bucket_lifecycle_configuration":
        for rule in after.get("rule") or []:
            days = dig(rule, "expiration", "days")
            if rule.get("status") == "Enabled" and days:
                yield from _expiry(name, days, facts)
            old_versions = rule.get("status") == "Enabled" and rule.get("noncurrent_version_expiration")
            if old_versions and (loss := data_loss(facts, f"{name} deletes old versions kept for recovery")):
                yield loss


def _expiry(name: str, days: int | None, facts: Facts) -> Iterator[Finding]:
    old_enough = facts.oldest_object_days is None or days is None or facts.oldest_object_days >= days
    if old_enough and (loss := data_loss(facts, f"{name} expires anything older than {days} days")):
        yield loss
