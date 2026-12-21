"""Config-driven formatter registry (OpenCode-style ``formatters``).

A formatter is enabled by naming it under ``formatters:`` in ``config.yaml``::

    formatters:
      python:
        command: ["ruff", "format", "{file}"]
        extensions: [".py"]
      prettier: {}          # enable the built-in preset for its extensions
      noisy: false          # disable / remove

The registry is opt-in: with no ``formatters`` entries nothing runs.  Configured
formatters run automatically after host-side file writes (``write_file`` /
``patch``) and on demand via ``hermes formatter run``.

Semantics (kept deliberately small):

* entries are matched by file extension in config order; the first match wins;
* ``{file}`` in a command token is replaced with the absolute path; when no token
  carries the placeholder the path is appended as the last argument;
* ``command`` is a list (or a string split with :func:`shlex.split`), never run
  through a shell;
* ``environment`` is merged over the inherited process environment;
* a missing binary or a formatter that fails never fails the file write — the
  result says ``skipped`` / ``success: false`` and the written content stands.
"""

from __future__ import annotations

import hashlib
import logging
import os
import shlex
import shutil
import subprocess
from dataclasses import dataclass, field
from typing import Any, Mapping, Optional, Sequence

from hermes_cli._subprocess_compat import windows_hide_flags

logger = logging.getLogger(__name__)

DEFAULT_TIMEOUT = 30.0


@dataclass(frozen=True)
class Formatter:
    """One resolved formatter entry."""

    name: str
    command: tuple[str, ...]
    extensions: tuple[str, ...]
    environment: Mapping[str, str] = field(default_factory=dict)
    timeout: float = DEFAULT_TIMEOUT
    builtin: bool = False

    @property
    def binary(self) -> str:
        return self.command[0]

    @property
    def available(self) -> bool:
        return shutil.which(self.binary) is not None

    def display_command(self) -> str:
        return " ".join(shlex.quote(tok) for tok in self.command)


# Built-in presets, enabled only when named under ``formatters:``.  Users can
# override ``command`` / ``extensions`` or disable one with ``<name>: false``.
BUILTIN_FORMATTERS: dict[str, dict[str, Any]] = {
    "ruff": {
        "command": ["ruff", "format", "{file}"],
        "extensions": [".py", ".pyi"],
    },
    "prettier": {
        "command": ["prettier", "--write", "{file}"],
        "extensions": [".js", ".jsx", ".ts", ".tsx", ".json", ".css", ".scss", ".md", ".yaml", ".yml"],
    },
    "gofmt": {
        "command": ["gofmt", "-w", "{file}"],
        "extensions": [".go"],
    },
    "rustfmt": {
        "command": ["rustfmt", "{file}"],
        "extensions": [".rs"],
    },
    "clang-format": {
        "command": ["clang-format", "-i", "{file}"],
        "extensions": [".c", ".h", ".cc", ".cpp", ".hpp"],
    },
}


@dataclass
class FormatResult:
    """Outcome of one formatter run (or a skipped lookup)."""

    formatter: Optional[str] = None
    success: bool = True
    changed: bool = False
    skipped: bool = False
    output: str = ""
    message: str = ""

    def to_dict(self) -> dict[str, Any]:
        data: dict[str, Any] = {
            "formatter": self.formatter,
            "success": self.success,
            "changed": self.changed,
        }
        if self.skipped:
            data["skipped"] = True
        if self.message:
            data["message"] = self.message
        if self.output:
            data["output"] = self.output
        return data


def _normalize_extensions(value: Any) -> tuple[str, ...]:
    if isinstance(value, str):
        value = [value]
    if not isinstance(value, (list, tuple)):
        raise ValueError("extensions must be a list of extensions")
    extensions: list[str] = []
    for raw in value:
        if not isinstance(raw, str) or not raw.strip():
            raise ValueError(f"invalid extension {raw!r}")
        ext = raw.strip().lower()
        if not ext.startswith("."):
            ext = "." + ext
        if ext not in extensions:
            extensions.append(ext)
    if not extensions:
        raise ValueError("extensions must not be empty")
    return tuple(extensions)


def _normalize_command(value: Any) -> tuple[str, ...]:
    if isinstance(value, str):
        parts = shlex.split(value)
    elif isinstance(value, (list, tuple)):
        parts = list(value)
    else:
        raise ValueError("command must be a string or a list of strings")
    if not parts or not all(isinstance(p, str) and p for p in parts):
        raise ValueError("command must contain at least one non-empty string")
    return tuple(parts)


def _normalize_environment(value: Any) -> dict[str, str]:
    if value is None:
        return {}
    if not isinstance(value, Mapping):
        raise ValueError("environment must be a mapping")
    env: dict[str, str] = {}
    for key, val in value.items():
        if not isinstance(key, str) or not key or "=" in key:
            raise ValueError(f"invalid environment key {key!r}")
        env[key] = "" if val is None else str(val)
    return env


def _build_formatter(name: str, entry: Any) -> Optional[Formatter]:
    """One ``formatters.<name>`` entry → Formatter, or None when disabled/invalid."""
    preset = BUILTIN_FORMATTERS.get(name)
    if entry is False or entry is None:
        return None
    if entry is True:
        spec: dict[str, Any] = {}
    elif isinstance(entry, Mapping):
        spec = dict(entry)
    else:
        logger.warning("Ignoring formatter %r: expected a mapping or boolean", name)
        return None
    if spec.get("enabled") is False:
        return None
    try:
        raw_command = spec.get("command", preset["command"] if preset else None)
        raw_extensions = spec.get("extensions", preset["extensions"] if preset else None)
        if raw_command is None:
            raise ValueError("missing command (and no built-in preset with that name)")
        if raw_extensions is None:
            raise ValueError("missing extensions (and no built-in preset with that name)")
        command = _normalize_command(raw_command)
        extensions = _normalize_extensions(raw_extensions)
        environment = _normalize_environment(spec.get("environment"))
        timeout_val = spec.get("timeout", DEFAULT_TIMEOUT)
        if isinstance(timeout_val, bool) or not isinstance(timeout_val, (int, float)) or timeout_val <= 0:
            raise ValueError(f"timeout must be a positive number, got {timeout_val!r}")
    except ValueError as exc:
        logger.warning("Ignoring formatter %r: %s", name, exc)
        return None
    return Formatter(
        name=name,
        command=command,
        extensions=extensions,
        environment=environment,
        timeout=float(timeout_val),
        builtin=preset is not None and "command" not in spec and "extensions" not in spec,
    )


def load_formatters(config: Optional[Mapping[str, Any]] = None) -> list[Formatter]:
    """Resolve the active formatter registry from ``config`` (default: merged config.yaml).

    A malformed section or entry is logged and skipped; it never raises into a file write.
    """
    if config is None:
        try:
            from hermes_cli.config import load_config_readonly

            config = load_config_readonly()
        except Exception:  # config unavailable (e.g. early bootstrap) → no formatters
            logger.debug("formatters: config unavailable", exc_info=True)
            return []
    raw = config.get("formatters") if isinstance(config, Mapping) else None
    if raw is None:
        return []
    if not isinstance(raw, Mapping):
        logger.warning("Ignoring formatters config: expected a mapping, got %s", type(raw).__name__)
        return []
    formatters: list[Formatter] = []
    for name, entry in raw.items():
        if not isinstance(name, str) or not name.strip():
            logger.warning("Ignoring formatter with invalid name %r", name)
            continue
        formatter = _build_formatter(name.strip(), entry)
        if formatter is not None:
            formatters.append(formatter)
    return formatters


def resolve_formatter(path: str, formatters: Sequence[Formatter]) -> Optional[Formatter]:
    """First configured formatter whose extensions include ``path``'s extension."""
    ext = os.path.splitext(path)[1].lower()
    if not ext:
        return None
    for formatter in formatters:
        if ext in formatter.extensions:
            return formatter
    return None


def render_command(formatter: Formatter, path: str) -> list[str]:
    """Expand ``{file}`` tokens; append ``path`` when no token carries the placeholder."""
    rendered = [token.replace("{file}", path) for token in formatter.command]
    if not any("{file}" in token for token in formatter.command):
        rendered.append(path)
    return rendered


def _digest(path: str) -> Optional[str]:
    try:
        with open(path, "rb") as fh:
            return hashlib.sha256(fh.read()).hexdigest()
    except OSError:
        return None


def format_file(
    path: str,
    *,
    formatters: Optional[Sequence[Formatter]] = None,
    config: Optional[Mapping[str, Any]] = None,
    cwd: Optional[str] = None,
) -> FormatResult:
    """Run the formatter matching ``path`` (or report why nothing ran).

    Never raises: a missing binary, timeout, non-zero exit or OS error comes back as
    an unsuccessful/skipped :class:`FormatResult`.  The file is only modified by the
    formatter command itself.
    """
    registry = list(formatters) if formatters is not None else load_formatters(config)
    abs_path = os.path.abspath(os.path.expanduser(path))
    formatter = resolve_formatter(abs_path, registry)
    if formatter is None:
        ext = os.path.splitext(abs_path)[1].lower()
        return FormatResult(
            formatter=None, skipped=True,
            message=f"no formatter configured for {ext or 'extensionless files'}")
    if not os.path.exists(abs_path):
        return FormatResult(formatter=formatter.name, success=False, message=f"file not found: {abs_path}")
    executable = shutil.which(formatter.binary)
    if executable is None:
        return FormatResult(
            formatter=formatter.name, skipped=True,
            message=f"formatter '{formatter.name}' is not installed (missing binary '{formatter.binary}')")
    argv = render_command(formatter, abs_path)
    argv[0] = executable  # honor PATH resolution the availability check used
    before = _digest(abs_path)
    env = dict(os.environ)
    env.update(formatter.environment)
    run_cwd = cwd or os.path.dirname(abs_path) or None
    try:
        proc = subprocess.run(
            argv,
            cwd=run_cwd,
            env=env,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=formatter.timeout,
            creationflags=windows_hide_flags(),
            check=False,
        )
    except subprocess.TimeoutExpired:
        return FormatResult(
            formatter=formatter.name, success=False,
            message=f"formatter '{formatter.name}' timed out after {formatter.timeout:g}s")
    except OSError as exc:
        return FormatResult(formatter=formatter.name, success=False, message=f"failed to run formatter: {exc}")
    after = _digest(abs_path)
    changed = before is not None and after is not None and before != after
    output = (proc.stdout or "").strip()
    return FormatResult(
        formatter=formatter.name,
        success=proc.returncode == 0,
        changed=changed,
        output=output,
        message="" if proc.returncode == 0 else f"formatter '{formatter.name}' exited with status {proc.returncode}",
    )


__all__ = [
    "BUILTIN_FORMATTERS",
    "DEFAULT_TIMEOUT",
    "FormatResult",
    "Formatter",
    "format_file",
    "load_formatters",
    "render_command",
    "resolve_formatter",
]
