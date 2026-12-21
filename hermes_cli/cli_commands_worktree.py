"""``/worktree`` helpers split out of ``cli_commands_mixin``: creating/entering a fresh tree
and switching an existing session between registered worktrees."""

from __future__ import annotations

import os
import subprocess
from pathlib import Path

from agent.i18n import t
from hermes_cli.cli_commands_session_tools import _t


def enter_new_worktree(cli, wt_info) -> bool:
    """Move *cli*'s session into the fresh tree -> True when the session's tools now run there.

    A gateway refusal (e.g. ``session_busy``) moved nothing: the fresh tree is removed now instead of
    sitting unlisted until quit, and an earlier active tree stays active. A chdir failure after the
    gateway accepted the move leaves only this process behind, so it is reported as that."""
    import cli as _cli
    from hermes_cli.cli_chat_error_copy import refusal_text
    from hermes_cli.gateway_automation import gateway_connection
    from hermes_cli.gateway_client import GatewayClientError
    from hermes_cli.gateway_session_store import move_cli_workspace
    try:
        move_cli_workspace(cli, wt_info)  # the gateway session's tools, then this process
    except GatewayClientError as e:
        # ``session_busy``: a turn is running on the session, here or in another client. Say what /branch
        # and /resume say for that, not the reason code.
        busy = str(e) == "session_busy"
        print(f"  {_t('shared.agent_busy', command='/worktree new') if busy else _t('worktree.enter_failed', error=refusal_text(e))}")
        active = _cli._active_worktree
        _cli._cleanup_worktree(wt_info)
        _cli._active_worktree = active
        return False
    except OSError as e:
        if gateway_connection(cli) is None:  # a local session: nothing moved
            print(f"  {_t('worktree.enter_failed', error=e)}")
            return False
        print(f"  {t('cli.session.cwd_enter_failed', path=wt_info['path'], error=e)}")
    return True


def _path_key(path) -> str:
    return os.path.normcase(os.path.realpath(str(path)))


def _git_worktree_entries(repo_root: str) -> list[dict]:
    """Parse ``git worktree list --porcelain`` -> ``[{path, branch, head, main, bare}]`` ([] on failure)."""
    try:
        result = subprocess.run(
            ["git", "worktree", "list", "--porcelain"], capture_output=True, text=True,
            encoding="utf-8", errors="replace", timeout=10, cwd=repo_root, check=False)
    except Exception:
        return []
    if result.returncode != 0:
        return []
    entries: list[dict] = []
    current: dict = {}

    def _flush() -> None:
        path = current.get("path")
        if not path:
            return
        entries.append({
            "path": path,
            "branch": current.get("branch", ""),
            "head": current.get("head", ""),
            "bare": bool(current.get("bare")),
            "main": not entries and not current.get("bare"),
        })

    for raw in result.stdout.splitlines():
        line = raw.rstrip()
        if not line:
            _flush()
            current = {}
        elif line.startswith("worktree "):
            current["path"] = line[len("worktree "):]
        elif line.startswith("branch refs/heads/"):
            current["branch"] = line[len("branch refs/heads/"):]
        elif line.startswith("HEAD "):
            current["head"] = line[len("HEAD "):]
        elif line == "bare":
            current["bare"] = True
    _flush()
    for entry in entries:
        if entry["bare"]:
            entry["main"] = False
    return entries


def resolve_worktree_target(repo_root: str, query: str) -> dict | None:
    """Find a registered worktree of *repo_root*'s repo by path, name, branch, or ``main``.

    Matching order: an exact path (absolute, ~-expanded, or relative to *repo_root*/cwd), the
    literal ``main`` keyword or the main checkout's directory name, a branch (``foo`` also matches
    ``hermes/foo``), then a linked tree's basename. Missing directories and bare entries are
    skipped. Returns ``{path, branch, head, main, managed, repo_root}`` with ``repo_root`` the
    repo's main checkout, or None.
    """
    query = (query or "").strip()
    if not query:
        return None
    entries = [e for e in _git_worktree_entries(repo_root) if os.path.isdir(e["path"])]
    if not entries:
        return None
    main_entry = next((e for e in entries if e["main"]), entries[0])
    main_root = main_entry["path"]
    expanded = os.path.expanduser(query)
    path_keys = {_path_key(expanded)} if os.path.isabs(expanded) else {
        _path_key(Path(repo_root) / expanded), _path_key(Path(os.getcwd()) / expanded)}
    match = next((e for e in entries if _path_key(e["path"]) in path_keys), None)
    if match is None and (query.lower() in {"main", "back"} or Path(main_root).name == query):
        match = main_entry
    if match is None:
        match = next((e for e in entries if e["branch"] in {query, f"hermes/{query}"}), None)
    if match is None:
        match = next((e for e in entries if Path(e["path"]).name == query), None)
    if match is None:
        return None
    managed_root = Path(main_root) / ".worktrees"
    return {
        "path": match["path"],
        "branch": match["branch"],
        "head": match.get("head", ""),
        "main": bool(match["main"]),
        "managed": _path_key(match["path"]) != _path_key(main_root)
        and _path_key(Path(match["path"]).parent) == _path_key(managed_root),
        "repo_root": main_root,
    }


def worktree_info(entry: dict) -> dict:
    """The ``{path, branch, repo_root}`` shape the session move/status helpers expect."""
    branch = entry.get("branch") or (f"detached @{entry['head'][:8]}" if entry.get("head") else "")
    return {"path": entry["path"], "branch": branch, "repo_root": entry["repo_root"]}


def switch_worktree(cli, wt_info, *, record: bool = False, command: str = "/worktree switch") -> bool:
    """Move *cli*'s session into an existing worktree (or the main checkout) -> True on success.

    Nothing is created, so a refused move (``session_busy``) or a failed chdir leaves the tree and
    the session's active-tree pointer as they were. *record* is only for Hermes-managed
    ``.worktrees/`` trees a resume may recreate; the main checkout and external trees are not
    recorded."""
    from hermes_cli.cli_chat_error_copy import refusal_text
    from hermes_cli.gateway_automation import gateway_connection
    from hermes_cli.gateway_client import GatewayClientError
    from hermes_cli.gateway_session_store import move_cli_workspace
    try:
        move_cli_workspace(cli, wt_info, record=record)
    except GatewayClientError as e:
        busy = str(e) == "session_busy"
        print(f"  {_t('shared.agent_busy', command=command) if busy else _t('worktree.switch_failed', path=wt_info['path'], error=refusal_text(e))}")
        return False
    except OSError as e:
        if gateway_connection(cli) is None:  # a local session: nothing moved
            print(f"  {_t('worktree.switch_failed', path=wt_info['path'], error=e)}")
            return False
        print(f"  {t('cli.session.cwd_enter_failed', path=wt_info['path'], error=e)}")
    return True
