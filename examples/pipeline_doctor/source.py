"""The repository at the commit that failed. The doctor may ask to read more of it. It cannot write."""

from __future__ import annotations

import re
from collections.abc import Callable, Iterable

LIST_CHARS = 3000  # names of other files, in the first question
MAX_WANTED = 3  # files for one request
AROUND = 25  # lines shown before and after a place that the log names
WIDE = 60  # the same, for a file that the model asked for

# Never read, whoever asks: these hold keys, and the text may go to a model outside this machine.
PRIVATE = re.compile(
    r"(^|/)(\.env[^/]*|id_(rsa|dsa|ecdsa|ed25519)|[^/]*\.(pem|key|p12|pfx|jks|tfstate|tfvars))$", re.I
)
NOT_TEXT = re.compile(r"\.(svg|png|jpe?g|gif|ico|webp|pdf|mp[34]|wav|zip|t?gz|woff2?|ttf|lock)$", re.I)
WANTED = re.compile(r"(?:\./)?(.+?)(?::(\d+))?(?::\d+)?")


class Source:
    def __init__(self, paths: Iterable[str], fetch: Callable[[str], str]) -> None:
        self.paths = frozenset(path for path in paths if not PRIVATE.search(path))
        self._fetch = fetch
        self._texts: dict[str, str] = {}

    def read(self, path: str) -> str:
        if path not in self.paths:
            raise KeyError(path)
        if path not in self._texts:
            self._texts[path] = self._fetch(path)
        return self._texts[path]

    def names(self, log: str, limit: int = LIST_CHARS) -> list[str]:
        """Files the model may ask for. If there are too many, those named in the log come first."""
        words = set(re.findall(r"\w+", log.lower()))

        def order(path: str) -> tuple[bool, int, str]:
            stem = path.rpartition("/")[2].partition(".")[0].lower()
            return stem not in words, path.count("/"), path

        names: list[str] = []
        for path in sorted((p for p in self.paths if not NOT_TEXT.search(p)), key=order):
            limit -= len(path) + 5  # quotes, comma, line break
            if limit < 0:
                break
            names.append(path)
        return names

    def parts(self, wanted: list[str], log: str, limit: int) -> tuple[dict[str, str], list[str]]:
        """The files asked for, or the part that matters most of a long one; and the names not found."""
        found: dict[str, int] = {}
        missing = []
        for name in wanted:
            match = WANTED.fullmatch(name.strip())
            path = match[1] if match else name
            if path in self.paths:
                found.setdefault(path, int(match[2] or 0) if match else 0)
            else:
                missing.append(name)
        chosen = list(found.items())[:MAX_WANTED]
        shown: dict[str, str] = {}
        for n, (path, line) in enumerate(chosen):
            text = self.read(path)
            share = limit // (len(chosen) - n)
            part = (
                text if len(text) <= share else excerpt(text, [line or busiest_line(text, log)], share, WIDE)
            )
            if part:
                shown[path] = part
                limit -= len(part)
        return shown, missing


def excerpt(text: str, around: list[int], limit: int, reach: int = AROUND) -> str:
    """The whole file if it is short, otherwise the lines around the first place in question, or nothing."""
    if len(text) <= limit // 2:
        return text
    lines = text.splitlines(keepends=True)
    middle = min(max(around[0] if around else 1, 1), len(lines))
    while reach:
        part = "".join(lines[max(0, middle - 1 - reach) : middle + reach])
        if len(part) <= limit:
            return part
        reach //= 2
    return ""


def busiest_line(text: str, log: str) -> int:
    """The line that shares the most words with the log."""
    words = set(re.findall(r"\w{5,}", log))
    shared = [len(words & set(re.findall(r"\w{5,}", line))) for line in text.splitlines()]
    return shared.index(max(shared)) + 1 if shared else 1
