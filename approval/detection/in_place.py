"""In-place editor operand guard for Hermes's own config.yaml and .env.

The old regex matched the protected path anywhere after ``sed -i``: that both missed a relative
operand after ``cd ~/.hermes`` and fired when the path was merely inside the sed program or named
a sibling like ``config.yaml.bak``. This matcher walks the shell segments, tracks a ``cd`` into a
Hermes home, and parses each editor's own options to inspect only its real file operands.
"""

from __future__ import annotations

import os
import re

_HERMES_HOME_CWD_RE = re.compile(
    r'^(?:~\/\.hermes|(?:\$home|\$\{home\})/\.hermes|(?:\$hermes_home|\$\{hermes_home\}))'
    r'(?:/profiles/[^/\s"\'`]+)?\/?$'
)
_PERL_OPTS_WITH_ARG = frozenset("eEI M mF0".replace(" ", ""))
_RUBY_OPTS_WITH_ARG = frozenset("eECFI K r".replace(" ", ""))


def _tokens(text: str, start: int):
    from approval.detection import patterns
    rest = patterns._shell_command_segment(text, start)
    return patterns._shell_segment_tokens(rest, 0)


def _hermes_target(path: str, in_hermes_cwd: bool) -> bool:
    from approval.detection import patterns
    target = path.strip().rstrip(")")
    if in_hermes_cwd and target in {"config.yaml", ".env", "./config.yaml", "./.env"}:
        return True
    for pattern in (patterns._HERMES_CONFIG_PATH, patterns._HERMES_ENV_PATH):
        match = re.match(pattern, target, re.IGNORECASE)
        if match:
            suffix = target[match.end():]
            # A backup sibling (`config.yaml.bak`, `.env.bak`) is not the policy file. An
            # expansion/escape/path-glue suffix can still name it after the shell expands, so
            # keep the fail-closed behavior there.
            if not suffix or suffix[0] in "${\\//":
                return True
    return False


def _cd_target(tokens: list[str]) -> str | None:
    for token in tokens[1:]:
        if token == "--":
            continue
        if token.startswith("-") and token != "-":
            continue
        return token
    return None


def _sed_long_option(token: str, kind: str) -> tuple[bool, bool, bool]:
    option, equals, _ = token.partition("=")
    if option == "--in-place":
        return kind == "sed-long", False, False
    if option in ("--expression", "--file"):
        return False, True, not equals
    return False, False, False


def _sed_short_options(body: str, kind: str) -> tuple[bool, bool, bool]:
    for pos, char in enumerate(body):
        if char == "i":
            return kind == "sed", False, False  # the rest is an optional backup suffix
        if char in ("e", "f"):
            return False, True, pos == len(body) - 1
    return False, False, False


def _script_short_options(body: str, name: str, kind: str) -> tuple[bool, bool, bool]:
    in_place = False
    with_arg = _PERL_OPTS_WITH_ARG if name == "perl" else _RUBY_OPTS_WITH_ARG
    for pos, char in enumerate(body):
        if char == "i":
            in_place = kind == "script"
            if pos + 1 < len(body) and body[pos + 1] == ".":
                break
            continue
        if char in with_arg:
            return in_place, char in ("e", "E"), pos == len(body) - 1
    return in_place, False, False


def _parse_operands(name: str, tokens: list[str], kind: str) -> tuple[bool, list[str]]:
    """Return ``(in_place, file_operands)`` from the editor's own option grammar."""
    in_place = False
    expression = False
    positionals: list[str] = []
    index = 1
    while index < len(tokens):
        token = tokens[index]
        index += 1
        if token == "--":
            positionals.extend(tokens[index:])
            break
        if token.startswith("-") and token != "-":
            if name == "sed" and token.startswith("--"):
                new_in_place, new_expression, consumes_next = _sed_long_option(token, kind)
            elif token.startswith("--"):
                continue
            elif name == "sed":
                new_in_place, new_expression, consumes_next = _sed_short_options(token[1:], kind)
            else:
                new_in_place, new_expression, consumes_next = _script_short_options(token[1:], name, kind)
            in_place = in_place or new_in_place
            expression = expression or new_expression
            if consumes_next:
                index += 1
            continue
        positionals.append(token)
    if not in_place:
        return False, []
    # Without -e/-f the first positional is sed/perl/ruby's script and the rest are files.
    # A lone positional is malformed (e.g. IFS-obfuscated `sed${IFS}-i path`); fail closed on it.
    if expression or len(positionals) == 1:
        return True, positionals
    return True, positionals[1:]


class InPlaceHermesEditMatcher:
    """Detect an in-place edit whose operand is Hermes's config.yaml or .env.

    ``kind`` is ``sed`` (short -i), ``sed-long`` (--in-place), or ``script`` (perl/ruby -i).
    """

    def __init__(self, kind: str):
        self.kind = kind

    def _fallback_search(self, segment: str) -> bool:
        """Malformed quoting: keep the old fail-closed text check (prose rows parse cleanly)."""
        from approval.detection import patterns
        targets = rf"(?:{patterns._HERMES_CONFIG_PATH}|{patterns._HERMES_ENV_PATH})"
        if self.kind == "sed":
            pattern = rf"\bsed\s+-[^\s]*i.*{targets}"
        elif self.kind == "sed-long":
            pattern = rf"\bsed\s+--in-place\b.*{targets}"
        else:
            pattern = rf"\b(?:perl|ruby)\b.*(?:^|\s)-[^\s]*i\b.*{targets}"
        return bool(re.search(pattern, segment, re.IGNORECASE))

    def search(self, text: str):
        if "config.yaml" not in text and ".env" not in text:
            return None
        from approval.detection import patterns
        in_hermes = False
        for segment in patterns._iter_top_level_shell_segments(text):
            if patterns._shell_segment_tokens(segment, 0) is None:
                if self._fallback_search(segment):
                    return True
                continue
            words = list(patterns._iter_shell_command_word_spans(segment))
            if not words:
                continue
            for start, _end, word in words:
                name = os.path.basename(
                    patterns._deobfuscate_shell_word_for_detection(word)
                ).lower().removesuffix(".exe")
                if name == "cd":
                    tokens = _tokens(segment, start)
                    target = _cd_target(tokens) if tokens else None
                    if target is not None:
                        target = target.strip().rstrip("/)")
                        if (_HERMES_HOME_CWD_RE.fullmatch(target)
                                or (in_hermes and re.fullmatch(r"profiles/[^/\s\"'`]+", target))):
                            in_hermes = True
                        else:
                            in_hermes = False
                    break
                if name in ("sed", "perl", "ruby"):
                    tokens = _tokens(segment, start)
                    if not tokens:
                        continue
                    in_place, operands = _parse_operands(name, tokens, self.kind)
                    if in_place and any(_hermes_target(operand, in_hermes) for operand in operands):
                        return True
        return None
