"""Named references: aliases for external directories and cached remote git repositories.

A reference is declared under ``references:`` in ``config.yaml``::

    references:
      docs: ../product-docs
      effect:
        repository: Effect-TS/effect
        branch: main
        description: Use for Effect APIs

Local entries resolve relative to the directory holding ``config.yaml``. Remote entries are
cloned once per normalized remote + branch under
``<HERMES_HOME>/references/repos/<host>/<path>[@<branch>]`` and reused by ``@ref:<alias>``.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Mapping
from urllib.parse import quote, unquote, urlsplit


class ReferenceConfigError(ValueError):
    """A reference declaration or alias is invalid."""


class ReferenceSyncError(RuntimeError):
    """Cloning or refreshing a remote reference failed."""


@dataclass(frozen=True)
class NamedReference:
    alias: str
    kind: str  # "path" | "git"
    path: Path | None = None
    repository: str | None = None
    branch: str | None = None
    description: str = ""
    hidden: bool = False
    raw: Any = None


@dataclass(frozen=True)
class RemoteLocation:
    url: str
    host: str
    path: str  # normalized repository path without .git or leading slash
    branch: str | None = None


_ALIAS_FORBIDDEN = re.compile(r"[/\\\s`,]")
_BRANCH_RE = re.compile(r"^[A-Za-z0-9/_.-]+$")
_HOST_RE = re.compile(r"^[a-z0-9](?:[a-z0-9.-]*[a-z0-9])?$")
_SEGMENT_RE = re.compile(r"^[A-Za-z0-9._-]+$")
_SCP_RE = re.compile(r"^(?:(?P<user>[^@\s/:]+)@)?(?P<host>[A-Za-z0-9][A-Za-z0-9.-]*):(?P<path>.+)$")
_WINDOWS_DRIVE_RE = re.compile(r"^[A-Za-z]:[\\/]")


# ── Validation / normalization ───────────────────────────────────────────────

def validate_alias(alias: Any) -> str:
    if not isinstance(alias, str):
        raise ReferenceConfigError("reference alias must be a string")
    if not alias or alias != alias.strip():
        raise ReferenceConfigError("reference alias must be non-empty without surrounding whitespace")
    if _ALIAS_FORBIDDEN.search(alias):
        raise ReferenceConfigError(
            f"invalid reference alias {alias!r}: aliases cannot contain '/', '\\\\', whitespace, a backtick, or a comma")
    if any(ord(ch) < 32 or ord(ch) == 127 for ch in alias):
        raise ReferenceConfigError(f"invalid reference alias {alias!r}: control characters are not allowed")
    if len(alias) > 64:
        raise ReferenceConfigError(f"invalid reference alias {alias!r}: aliases are limited to 64 characters")
    return alias


def validate_branch(branch: Any) -> str | None:
    if branch is None or branch == "":
        return None
    if not isinstance(branch, str):
        raise ReferenceConfigError("reference branch must be a string")
    if branch.startswith("-") or ".." in branch or not _BRANCH_RE.fullmatch(branch):
        raise ReferenceConfigError(
            f"invalid reference branch {branch!r}: use letters, numbers, '/', '_', '.', or '-', "
            "without a leading '-' or '..'")
    if branch.startswith("/") or branch.endswith("/") or "//" in branch:
        raise ReferenceConfigError(f"invalid reference branch {branch!r}: empty path segment")
    return branch


def _validate_host(host: str) -> str:
    host = (host or "").strip().lower()
    if not _HOST_RE.fullmatch(host):
        raise ReferenceConfigError(f"invalid repository host {host!r}")
    return host


def _validate_remote_path(raw_path: str, *, original: str) -> str:
    path = (raw_path or "").strip().strip("/")
    path = path.removesuffix(".git")
    parts = [part for part in path.split("/") if part]
    if not parts or any(part in (".", "..") or not _SEGMENT_RE.fullmatch(part) for part in parts):
        raise ReferenceConfigError(f"invalid repository path in {original!r}")
    return "/".join(parts)


def normalize_remote(repository: str, branch: str | None = None) -> RemoteLocation:
    """Normalize a shorthand/URL/SCP repository into a clone URL and cache coordinates."""
    if not isinstance(repository, str) or not repository.strip():
        raise ReferenceConfigError("reference repository must be a non-empty string")
    raw = repository.strip()
    branch = validate_branch(branch)
    if any(ch.isspace() for ch in raw) or raw.startswith("-"):
        raise ReferenceConfigError(f"invalid repository {repository!r}")
    if any(ord(ch) < 32 or ord(ch) == 127 for ch in raw):
        raise ReferenceConfigError(f"invalid repository {repository!r}")

    if raw.startswith("file://"):
        parsed = urlsplit(raw)
        local_path = Path(unquote(parsed.path))
        if not local_path.is_absolute():
            raise ReferenceConfigError("file:// repositories must name an absolute path")
        resolved = local_path.expanduser().resolve(strict=False)
        digest = hashlib.sha256(str(resolved).encode("utf-8")).hexdigest()[:12]
        name = re.sub(r"[^A-Za-z0-9._-]+", "-", resolved.name or "repo").strip("-.") or "repo"
        if name.endswith(".git"):
            name = name[:-4] or "repo"
        return RemoteLocation(raw, "local", f"{name}-{digest}", branch)

    scheme_match = re.match(r"^([A-Za-z][A-Za-z0-9+.-]*)://", raw)
    if scheme_match:
        scheme = scheme_match.group(1).lower()
        if scheme == "file":
            raise ReferenceConfigError("local file repositories are not supported; use `path` instead")
        if scheme not in ("http", "https", "ssh", "git"):
            raise ReferenceConfigError(f"unsupported repository scheme {scheme!r}")
        parsed = urlsplit(raw)
        host = _validate_host(parsed.hostname or "")
        path = _validate_remote_path(parsed.path, original=raw)
        return RemoteLocation(raw, host, path, branch)

    if raw.startswith(("/", "./", "../", "~")) or _WINDOWS_DRIVE_RE.match(raw):
        raise ReferenceConfigError(
            f"repository {repository!r} looks like a local path; use a `path` reference for local directories")

    scp_match = _SCP_RE.match(raw)
    if scp_match:
        host = scp_match.group("host")
        if len(host) == 1 and host.isalpha():
            raise ReferenceConfigError(
                f"repository {repository!r} looks like a local path; use a `path` reference for local directories")
        host = _validate_host(host)
        path = _validate_remote_path(scp_match.group("path"), original=raw)
        return RemoteLocation(raw, host, path, branch)

    raw = raw.rstrip("/")
    parts = raw.split("/")
    if len(parts) < 2 or any(not part for part in parts):
        raise ReferenceConfigError(
            f"invalid repository {repository!r}: use GitHub 'owner/repo', a Git URL, or 'host/path'")
    if "." in parts[0]:
        host = _validate_host(parts[0])
        path = _validate_remote_path("/".join(parts[1:]), original=raw)
    else:
        host = "github.com"
        path = _validate_remote_path(raw, original=raw)
    return RemoteLocation(f"https://{host}/{path}.git", host, path, branch)


def references_cache_root(home: Path | None = None) -> Path:
    base = Path(home) if home is not None else _hermes_home()
    return base / "references" / "repos"


def checkout_path(location: RemoteLocation, *, home: Path | None = None) -> Path:
    suffix = f"@{quote(location.branch, safe='._-')}" if location.branch else ""
    parts = location.path.split("/")
    parts[-1] = f"{parts[-1]}{suffix}"
    return references_cache_root(home) / location.host / Path(*parts)


# ── Config parsing / persistence ─────────────────────────────────────────────

def _hermes_home() -> Path:
    from hermes_constants import get_hermes_home

    return get_hermes_home()


def _config_base_dir(config_path: Path | str | None = None) -> Path:
    if config_path is None:
        from hermes_cli.config import get_config_path

        config_path = get_config_path()
    return Path(config_path).expanduser().resolve().parent


def _resolve_config_path(value: str, base_dir: Path) -> Path:
    expanded = os.path.expandvars(os.path.expanduser(value))
    path = Path(expanded)
    if not path.is_absolute():
        path = Path(base_dir) / path
    return path.resolve(strict=False)


def _looks_like_path(value: str) -> bool:
    return value.startswith((".", "~", "/")) or bool(_WINDOWS_DRIVE_RE.match(value))


def parse_reference(alias: str, raw: Any, *, base_dir: Path) -> NamedReference:
    alias = validate_alias(alias)
    if isinstance(raw, str):
        value = raw.strip()
        if not value:
            raise ReferenceConfigError(f"reference {alias!r}: path/repository is empty")
        if _looks_like_path(value):
            return NamedReference(alias=alias, kind="path", path=_resolve_config_path(value, base_dir), raw=raw)
        normalize_remote(value)
        return NamedReference(alias=alias, kind="git", repository=value, raw=raw)
    if isinstance(raw, Mapping):
        data = dict(raw)
        path_value = data.get("path")
        repo_value = data.get("repository")
        if path_value is not None and repo_value is not None:
            raise ReferenceConfigError(f"reference {alias!r}: pass either `path` or `repository`, not both")
        if path_value is None and repo_value is None:
            raise ReferenceConfigError(f"reference {alias!r}: requires `path` or `repository`")
        description = data.get("description") or ""
        if not isinstance(description, str):
            raise ReferenceConfigError(f"reference {alias!r}: `description` must be a string")
        hidden = data.get("hidden", False)
        if not isinstance(hidden, bool):
            raise ReferenceConfigError(f"reference {alias!r}: `hidden` must be true or false")
        branch = validate_branch(data.get("branch"))
        if path_value is not None:
            if branch is not None:
                raise ReferenceConfigError(f"reference {alias!r}: `branch` only applies to a `repository`")
            if not isinstance(path_value, str) or not path_value.strip():
                raise ReferenceConfigError(f"reference {alias!r}: `path` must be a non-empty string")
            return NamedReference(
                alias=alias, kind="path", path=_resolve_config_path(path_value.strip(), base_dir),
                description=description, hidden=hidden, raw=raw)
        if not isinstance(repo_value, str) or not repo_value.strip():
            raise ReferenceConfigError(f"reference {alias!r}: `repository` must be a non-empty string")
        repository = repo_value.strip()
        normalize_remote(repository, branch)
        return NamedReference(
            alias=alias, kind="git", repository=repository, branch=branch,
            description=description, hidden=hidden, raw=raw)
    raise ReferenceConfigError(f"reference {alias!r}: expected a path/repository string or a mapping")


def _raw_reference_mapping(config: Mapping[str, Any] | None, config_path: Path | str | None) -> Mapping[str, Any]:
    if config is None:
        from hermes_cli.config import load_config_readonly

        try:
            config = load_config_readonly()
        except Exception as exc:
            raise ReferenceConfigError(f"could not read config: {exc}") from exc
    raw = config.get("references")
    if raw is None:
        return {}
    if not isinstance(raw, Mapping):
        raise ReferenceConfigError("config `references` must be a mapping of alias to path/repository")
    return raw


def load_references(
    config: Mapping[str, Any] | None = None, *, config_path: Path | str | None = None,
) -> dict[str, NamedReference]:
    raw = _raw_reference_mapping(config, config_path)
    base_dir = _config_base_dir(config_path)
    return {alias: parse_reference(alias, value, base_dir=base_dir) for alias, value in raw.items()}


def get_reference(
    alias: str, *, config: Mapping[str, Any] | None = None, config_path: Path | str | None = None,
) -> NamedReference:
    alias = validate_alias(alias)
    raw = _raw_reference_mapping(config, config_path)
    if alias not in raw:
        raise ReferenceConfigError(f"unknown reference {alias!r}")
    return parse_reference(alias, raw[alias], base_dir=_config_base_dir(config_path))


def _user_references_mapping() -> dict[str, Any]:
    from hermes_cli.config_store import ConfigStore

    store = ConfigStore.active()
    if not store.config_path.exists():
        return {}
    try:
        raw = store.read_unbuffered()
    except FileNotFoundError:
        return {}
    except Exception as exc:
        raise ReferenceConfigError(f"could not read config: {exc}") from exc
    existing = raw.get("references") if isinstance(raw, Mapping) else None
    if existing is None:
        return {}
    if not isinstance(existing, Mapping):
        raise ReferenceConfigError("config `references` must be a mapping of alias to path/repository")
    return dict(existing)


def _write_user_references(mapping: dict[str, Any]) -> None:
    from hermes_cli.config_store import ConfigStore

    store = ConfigStore.active()
    try:
        if mapping:
            store.set_key("references", mapping)
        else:
            store.unset_key("references")
    except Exception as exc:
        raise ReferenceConfigError(f"could not write config: {exc}") from exc


def save_reference(alias: str, entry: Mapping[str, Any]) -> NamedReference:
    alias = validate_alias(alias)
    entry_dict = dict(entry)
    mapping = _user_references_mapping()
    mapping[alias] = entry_dict
    _write_user_references(mapping)
    return parse_reference(alias, entry_dict, base_dir=_config_base_dir())


def add_reference(
    alias: str, *, path: str | None = None, repository: str | None = None, branch: str | None = None,
    description: str = "", hidden: bool = False, overwrite: bool = False,
    base_dir: Path | str | None = None,
) -> NamedReference:
    alias = validate_alias(alias)
    if path is None and repository is None:
        raise ReferenceConfigError("pass either `path` or `repository`")
    if path is not None and repository is not None:
        raise ReferenceConfigError("pass either `path` or `repository`, not both")
    if branch is not None and repository is None:
        raise ReferenceConfigError("`branch` only applies to a `repository`")
    if not isinstance(description, str):
        raise ReferenceConfigError("`description` must be a string")
    if not isinstance(hidden, bool):
        raise ReferenceConfigError("`hidden` must be true or false")
    entry: dict[str, Any] = {}
    if path is not None:
        if not isinstance(path, str) or not path.strip():
            raise ReferenceConfigError("`path` must be a non-empty string")
        p = Path(os.path.expandvars(os.path.expanduser(path.strip())))
        if not p.is_absolute():
            p = (Path(base_dir) if base_dir is not None else Path.cwd()) / p
        entry["path"] = str(p.resolve(strict=False))
    else:
        if not isinstance(repository, str) or not repository.strip():
            raise ReferenceConfigError("`repository` must be a non-empty string")
        branch = validate_branch(branch)
        repo = repository.strip()
        normalize_remote(repo, branch)
        entry["repository"] = repo
        if branch:
            entry["branch"] = branch
    if description:
        entry["description"] = description
    if hidden:
        entry["hidden"] = True
    mapping = _user_references_mapping()
    if alias in mapping and not overwrite:
        raise ReferenceConfigError(f"reference {alias!r} already exists (use --force to replace)")
    mapping[alias] = entry
    _write_user_references(mapping)
    return parse_reference(alias, entry, base_dir=_config_base_dir())


def remove_reference(alias: str) -> bool:
    alias = validate_alias(alias)
    mapping = _user_references_mapping()
    if alias not in mapping:
        return False
    del mapping[alias]
    _write_user_references(mapping)
    return True


# ── Git checkout cache ───────────────────────────────────────────────────────

def _git_env() -> dict[str, str]:
    from hermes_cli._subprocess_compat import noninteractive_git_env

    return noninteractive_git_env()


def _run_git(args: list[str], *, timeout: int) -> subprocess.CompletedProcess[str]:
    try:
        return subprocess.run(
            ["git", *args], capture_output=True, text=True, stdin=subprocess.DEVNULL,
            timeout=timeout, env=_git_env(), check=False)
    except FileNotFoundError as exc:
        raise ReferenceSyncError("git executable not found") from exc
    except subprocess.TimeoutExpired as exc:
        raise ReferenceSyncError(f"git {args[0]} timed out after {timeout}s") from exc


def _git_error(result: subprocess.CompletedProcess[str]) -> str:
    detail = (result.stderr or result.stdout or "").strip()
    return detail[-500:] if detail else f"git exited with status {result.returncode}"


def _clone(location: RemoteLocation, dest: Path, *, timeout: int) -> None:
    dest.parent.mkdir(parents=True, exist_ok=True)
    tmp_root = Path(tempfile.mkdtemp(prefix=f".{dest.name}.", dir=dest.parent))
    try:
        target = tmp_root / "repo"
        args = ["clone", "--quiet", "--depth", "1"]
        if location.branch:
            args += ["--branch", location.branch]
        args += ["--", location.url, str(target)]
        result = _run_git(args, timeout=timeout)
        if result.returncode != 0:
            raise ReferenceSyncError(f"clone failed: {_git_error(result)}")
        if dest.exists():
            # Another process populated the same remote+branch checkout while we cloned.
            return
        os.replace(target, dest)
    finally:
        shutil.rmtree(tmp_root, ignore_errors=True)


def _refresh(location: RemoteLocation, dest: Path, *, timeout: int) -> None:
    if not (dest / ".git").exists():
        shutil.rmtree(dest, ignore_errors=True)
        _clone(location, dest, timeout=timeout)
        return
    ref = location.branch or "HEAD"
    fetch = _run_git(["-C", str(dest), "fetch", "--quiet", "--depth", "1", "origin", ref], timeout=timeout)
    if fetch.returncode != 0:
        raise ReferenceSyncError(f"fetch failed: {_git_error(fetch)}")
    reset = _run_git(["-C", str(dest), "reset", "--hard", "--quiet", "FETCH_HEAD"], timeout=timeout)
    if reset.returncode != 0:
        raise ReferenceSyncError(f"reset failed: {_git_error(reset)}")


def ensure_checkout(
    reference: NamedReference, *, refresh: bool = False, timeout: int = 120, home: Path | None = None,
) -> Path:
    if reference.kind != "git":
        if reference.path is None:
            raise ReferenceConfigError(f"reference {reference.alias!r} has no path")
        return reference.path
    location = normalize_remote(reference.repository or "", reference.branch)
    dest = checkout_path(location, home=home)
    if not dest.exists():
        _clone(location, dest, timeout=timeout)
    elif refresh:
        _refresh(location, dest, timeout=timeout)
    return dest


def resolve_reference(
    reference: NamedReference, *, refresh: bool = False, timeout: int = 120, home: Path | None = None,
) -> Path:
    if reference.kind == "path":
        if reference.path is None:
            raise ReferenceConfigError(f"reference {reference.alias!r} has no path")
        return reference.path
    return ensure_checkout(reference, refresh=refresh, timeout=timeout, home=home)


def sync_reference(reference: NamedReference, *, timeout: int = 120, home: Path | None = None) -> Path:
    return resolve_reference(reference, refresh=True, timeout=timeout, home=home)


def reference_summary(reference: NamedReference, *, home: Path | None = None) -> dict[str, Any]:
    if reference.kind == "path":
        resolved = reference.path
    else:
        resolved = checkout_path(normalize_remote(reference.repository or "", reference.branch), home=home)
    return {
        "alias": reference.alias,
        "kind": reference.kind,
        "path": str(reference.path) if reference.path is not None else None,
        "repository": reference.repository,
        "branch": reference.branch,
        "description": reference.description,
        "hidden": reference.hidden,
        "resolved_path": str(resolved) if resolved is not None else None,
        "exists": bool(resolved and resolved.exists()),
    }


# ── CLI ──────────────────────────────────────────────────────────────────────

_ACTION_ALIASES = {"ls": "list", "rm": "remove"}


def _cli_add(args: Any) -> int:
    spec = add_reference(
        args.alias, path=getattr(args, "path", None), repository=getattr(args, "repository", None),
        branch=getattr(args, "branch", None), description=getattr(args, "description", "") or "",
        hidden=bool(getattr(args, "hidden", False)), overwrite=bool(getattr(args, "force", False)),
        base_dir=Path.cwd())
    target = spec.path if spec.kind == "path" else (
        spec.repository + (f" @ {spec.branch}" if spec.branch else ""))
    print(f"Added reference '{spec.alias}' -> {target}")
    return 0


def _cli_list(args: Any) -> int:
    refs = load_references()
    summaries = [reference_summary(spec) for spec in sorted(refs.values(), key=lambda s: s.alias)]
    if getattr(args, "json", False):
        print(json.dumps({"references": summaries}, indent=2))
        return 0
    if not summaries:
        print("No references configured. Add one with `hermes references add <alias> --path <dir>` "
              "or `--repository <owner/repo>`.")
        return 0
    for row in summaries:
        if row["kind"] == "path":
            target = row["path"]
            status = "" if row["exists"] else " (missing)"
        else:
            target = row["repository"] + (f" @ {row['branch']}" if row["branch"] else "")
            status = " (cached)" if row["exists"] else " (not cached)"
        suffix = f" — {row['description']}" if row["description"] else ""
        hidden = " [hidden]" if row["hidden"] else ""
        print(f"{row['alias']:<18} {row['kind']:<4} {target}{suffix}{status}{hidden}")
    return 0


def _cli_show(args: Any) -> int:
    spec = get_reference(args.alias)
    row = reference_summary(spec)
    if getattr(args, "json", False):
        print(json.dumps(row, indent=2))
        return 0
    print(f"alias:       {row['alias']}")
    print(f"kind:        {row['kind']}")
    if row["path"]:
        print(f"path:        {row['path']}")
    if row["repository"]:
        print(f"repository:  {row['repository']}")
    if row["branch"]:
        print(f"branch:      {row['branch']}")
    if row["description"]:
        print(f"description: {row['description']}")
    print(f"hidden:      {'yes' if row['hidden'] else 'no'}")
    print(f"resolved:    {row['resolved_path']}")
    print(f"exists:      {'yes' if row['exists'] else 'no'}")
    return 0


def _cli_remove(args: Any) -> int:
    if remove_reference(args.alias):
        print(f"Removed reference '{args.alias}'")
        return 0
    print(f"references: no such reference: {args.alias}", file=sys.stderr)
    return 1


def _cli_sync(args: Any) -> int:
    if args.alias:
        specs = [get_reference(args.alias)]
    else:
        specs = sorted(load_references().values(), key=lambda s: s.alias)
    timeout = int(getattr(args, "timeout", 120) or 120)
    results: list[dict[str, Any]] = []
    failed = 0
    for spec in specs:
        if spec.kind == "path":
            results.append({"alias": spec.alias, "kind": "path", "status": "local",
                            "path": str(spec.path) if spec.path else None})
            continue
        try:
            path = sync_reference(spec, timeout=timeout)
            results.append({"alias": spec.alias, "kind": "git", "status": "synced", "path": str(path)})
        except ReferenceSyncError as exc:
            failed += 1
            results.append({"alias": spec.alias, "kind": "git", "status": "error", "error": str(exc)})
    if getattr(args, "json", False):
        print(json.dumps({"references": results}, indent=2))
        return 1 if failed else 0
    if not results:
        print("No references configured.")
        return 0
    for row in results:
        if row["status"] == "error":
            print(f"✗ {row['alias']}: {row['error']}", file=sys.stderr)
        elif row["status"] == "local":
            print(f"- {row['alias']}: local reference ({row['path']}); nothing to sync")
        else:
            print(f"✓ {row['alias']} -> {row['path']}")
    return 1 if failed else 0


_HANDLERS = {
    "add": _cli_add,
    "list": _cli_list,
    "remove": _cli_remove,
    "show": _cli_show,
    "sync": _cli_sync,
}


def references_command(args: Any) -> int:
    action = getattr(args, "references_action", None)
    action = _ACTION_ALIASES.get(action, action)
    if not action:
        parser = getattr(args, "_references_parser", None)
        if parser is not None:
            parser.print_help()
        else:
            print("usage: hermes references <add|list|show|remove|sync> [options]", file=sys.stderr)
        return 0
    handler = _HANDLERS.get(action)
    if handler is None:
        print(f"references: unknown action: {action}", file=sys.stderr)
        return 1
    try:
        return handler(args)
    except ReferenceConfigError as exc:
        print(f"references: {exc}", file=sys.stderr)
        return 2
