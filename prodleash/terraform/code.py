"""Reads Terraform code before anything runs it. What can start a program, reach outside the folder, or is not
known here is refused. See docs/adr/0007-terraform-runs-in-a-sandbox.md.
"""

from __future__ import annotations

import re
from collections.abc import Iterator
from pathlib import PurePosixPath
from typing import Any

import hcl2
from hcl2.utils import SerializationOptions

from prodleash.live.plan import Refused

Files = dict[str, bytes]
Block = dict[str, Any]

MAX_FILES, MAX_BYTES = 500, 1_000_000
# Read by Terraform or OpenTofu besides *.tf. Nobody needs them here, and each is another way in.
OTHER_CODE = re.compile(r"\.(tf\.json|tofu|tofu\.json|tfstate|tfstate\.backup)$", re.I)
BLOCKS = {"terraform", "provider", "variable", "locals", "resource", "data", "output", "moved", "module"}
SETTINGS = {
    "terraform": {"required_version", "required_providers", "backend"},
    "provider": {"region", "alias", "default_tags"},
}
# Data sources that only describe. Others read secrets or files, or call a function while planning.
DATA = {
    "aws_ami", "aws_availability_zones", "aws_caller_identity", "aws_db_instance", "aws_db_subnet_group",
    "aws_ecs_cluster", "aws_iam_policy_document", "aws_iam_role", "aws_kms_alias", "aws_kms_key", "aws_lb",
    "aws_partition", "aws_region", "aws_route53_zone", "aws_security_group", "aws_security_groups",
    "aws_subnet", "aws_subnets", "aws_vpc",
}  # fmt: skip

# Possessive, so that code full of comments cannot keep the search busy for hours.
GAP = r"(?>\s+|/\*.*?\*/|(?:#|//)[^\n]*\n)*+"
READS = re.compile(rf"\b(file\w*|templatefile|templatestring){GAP}\(", re.S)
# The only accepted form: a fixed name inside the folder.
FIXED = re.compile(
    r"(file|filebase64|file(?:base64)?sha(?:256|512)|filesha1|filemd5|fileexists|templatefile)"
    r'\("(?:\$\{path\.module\}/)?([\w./-]+)"[,)]'
)
PLUGIN_FUNCTION = re.compile(rf"\bprovider{GAP}::", re.S)


def check_code(files: Files, providers: tuple[str, ...]) -> None:
    """Returns if the code may be planned. `providers` are names such as hashicorp/aws."""
    try:
        _check(files, providers)
    except (
        AttributeError,
        KeyError,
        TypeError,
        RecursionError,
    ) as error:  # a block where a value belongs, ...
        raise Refused(f"the code has an unexpected form ({type(error).__name__})") from None


def _check(files: Files, providers: tuple[str, ...]) -> None:
    if len(files) > MAX_FILES or sum(map(len, files.values())) > MAX_BYTES:
        raise Refused("the folder is too large to check")
    for path in files:
        if OTHER_CODE.search(path) or _hidden(path):
            raise Refused(f"{path}: this kind of file is not accepted")
    code = {path: _parse(path, data) for path, data in files.items() if path.endswith(".tf")}
    if not any("/" not in path for path in code):
        raise Refused("the folder contains no Terraform code")
    for path, blocks in code.items():
        if unknown := sorted(blocks.keys() - BLOCKS):
            raise Refused(f"{path}: {unknown[0]} is not accepted")
    for folder in {PurePosixPath(path).parent for path in code}:
        inside = {p: b for p, b in code.items() if PurePosixPath(p).parent == folder}
        names = _providers(inside, providers)
        for path, blocks in inside.items():
            _check_blocks(path, blocks, names, providers, set(code))
    texts = [text for blocks in code.values() for text in _texts(blocks)]
    for path, blocks in code.items():
        for text in _texts(blocks):
            _check_functions(path, text)
    if any("templatefile" in text for text in texts):
        for path in files.keys() - code.keys():  # a template can call functions too
            text = files[path].decode("utf-8", errors="replace")
            if ("${" in text or "%{" in text) and (READS.search(text) or PLUGIN_FUNCTION.search(text)):
                raise Refused(f"{path}: a template may not read files")


def _hidden(path: str) -> bool:
    return any(p.startswith(".terraform") and p != ".terraform.lock.hcl" for p in PurePosixPath(path).parts)


def _parse(path: str, data: bytes) -> dict[str, list[Block]]:
    try:
        parsed = hcl2.loads(
            data.decode("utf-8") + "\n", serialization_options=SerializationOptions(with_comments=False)
        )
    except Exception as error:  # the parser has many; whatever it is, we do not know what the code does
        raise Refused(f"{path}: cannot be read ({type(error).__name__})") from None
    for name, value in parsed.items():
        if not isinstance(value, list) or not all(isinstance(v, dict) for v in value):
            raise Refused(f"{path}: {name} stands outside a block")
    return parsed


def _name(text: Any) -> str:
    """A label or a fixed text, without its quotes."""
    found = str(text)
    if len(found) > 1 and found[0] == found[-1] == '"':
        found = found[1:-1]
    if not re.fullmatch(r"[\w./: ~<>=,!-]*", found):
        raise Refused(f"{found[:60]}: this has to be a fixed name")
    return found


def _own(block: Block) -> Block:
    """Without the parser's own mark. Only exactly that: a name in the code may look similar."""
    return {k: v for k, v in block.items() if not (k == "__is_block__" and v is True)}


def _inner(block: Block, labels: int) -> Iterator[tuple[tuple[str, ...], Block]]:
    """`{"aws_x": {"y": {...}}}` with two labels gives (("aws_x", "y"), {...})."""
    if labels == 0:
        yield (), _own(block)
        return
    for key, value in _own(block).items():
        if not isinstance(value, dict):
            raise Refused(f"{key}: a label is missing")
        for names, body in _inner(value, labels - 1):
            yield (_name(key), *names), body


def _providers(code: dict[str, dict[str, list[Block]]], allowed: tuple[str, ...]) -> dict[str, str]:
    """The names that this folder gives to its providers, and where each comes from."""
    names: dict[str, str] = {}
    for path, blocks in code.items():
        for block in blocks.get("terraform", []):
            for required in block.get("required_providers", []):
                for (name,), about in _inner({k: _wrap(v) for k, v in _own(required).items()}, 1):
                    source = _name(about.get("source", f"hashicorp/{name}"))
                    if source not in allowed:
                        raise Refused(f"{path}: the provider {source} is not on this target's list")
                    names[name] = source
    return names


def _wrap(value: Any) -> Any:
    return value if isinstance(value, dict) else {"version": value}


def _check_blocks(
    path: str, blocks: dict[str, list[Block]], names: dict[str, str], allowed: tuple[str, ...], code: set[str]
) -> None:
    def known(name: str) -> None:
        if names.get(name, f"hashicorp/{name}") not in allowed:
            raise Refused(f"{path}: the provider {name} is not on this target's list")

    for block in blocks.get("terraform", []):
        _only(path, "terraform", block)
        for backend in block.get("backend", []):
            for (kind,), body in _inner(backend, 1):
                if kind != "s3" or body:
                    raise Refused(
                        f'{path}: where the state is kept is set by the target; write backend "s3" {{}}'
                    )
    for block in blocks.get("provider", []):
        for (name,), body in _inner(block, 1):
            known(name)
            _only(path, "provider", body)
    for kind in ("resource", "data"):
        for block in blocks.get(kind, []):
            for (of, name), body in _inner(block, 2):
                chosen = str(body.get("provider", of.partition("_")[0])).strip("${}")
                known(chosen.partition(".")[0])
                made = {_name(key) for block in body.get("dynamic", []) for key in _own(block)}
                if found := sorted({"provisioner", "connection"} & (body.keys() | made)):
                    raise Refused(f"{path}: {of}.{name} has a {found[0]}, which runs commands")
                if kind == "data" and of not in DATA:
                    raise Refused(f"{path}: reading {of} is not accepted")
    for block in blocks.get("module", []):
        for (name,), body in _inner(block, 1):
            source = _name(body.get("source", ""))
            parts = PurePosixPath(source).parts  # none: the module would include itself, without end
            inside = source.startswith("./") and bool(parts) and ".." not in parts
            folder = PurePosixPath(path).parent / source
            if not inside or not any(PurePosixPath(p).parent == folder for p in code):
                raise Refused(f"{path}: the module {name} has to be a folder inside this one")


def _only(path: str, kind: str, body: Block) -> None:
    if unknown := sorted(_own(body).keys() - SETTINGS[kind]):
        raise Refused(f"{path}: {unknown[0]} is not accepted in a {kind} block")


def _texts(value: Any) -> Iterator[str]:
    if isinstance(value, str):
        yield value
    elif isinstance(value, dict):
        for key, item in value.items():
            yield str(key)
            yield from _texts(item)
    elif isinstance(value, list):
        for item in value:
            yield from _texts(item)


def _check_functions(path: str, text: str) -> None:
    if PLUGIN_FUNCTION.search(text):
        raise Refused(f"{path}: functions of a provider are not accepted")
    for call in READS.finditer(text):
        fixed = FIXED.match(text, call.start())
        if not fixed or fixed[2].startswith("/") or ".." in PurePosixPath(fixed[2]).parts:
            raise Refused(f"{path}: {call[1]} may only read a fixed name inside the folder")
        if fixed[1] == "templatefile" and fixed[2].endswith(".tf"):  # as a template, even its comments run
            raise Refused(f"{path}: Terraform code cannot be used as a template")
