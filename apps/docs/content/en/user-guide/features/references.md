---
sidebar_position: 10
sidebar_label: "Named References"
title: "Named References"
description: "Aliases for external directories and cached remote git repositories, attachable with @ref:"
---

# Named References

Named references give Hermes stable access to directories outside the current workspace — a sibling docs checkout, a shared library, or a remote Git repository — under a short alias. Declare them in `config.yaml` under `references:`, then attach one to a message with `@ref:<alias>`.

## Configuration

```yaml
references:
  docs: ../product-docs
  shared: ~/work/shared
  effect:
    repository: Effect-TS/effect
    branch: main
    description: Use for Effect APIs and runtime behavior
```

| Field | Local | Git | Description |
|---|---|---|---|
| `path` | Required | No | Local directory path |
| `repository` | No | Required | Remote Git repository (GitHub `owner/repo`, Git URL, `host/path`, or SCP-style remote) |
| `branch` | No | Optional | Branch to check out; defaults to the remote's default branch |
| `description` | Optional | Optional | Guidance shown when the reference is attached and in `@ref:` completions |
| `hidden` | Optional | Optional | Hide the alias from interactive `@ref:` completions (the reference still works) |

A string is shorthand: values starting with `./`, `../`, `~/`, `/`, or a Windows drive letter are local paths; anything else is a Git repository.

- Relative `path` values resolve from the directory containing `config.yaml`.
- `~` and environment variables in paths are expanded.
- Aliases cannot be empty or contain `/`, `\`, whitespace, a backtick, or a comma.
- Branch names may contain letters, numbers, `/`, `_`, `.`, and `-`, but cannot start with `-` or contain `..`.

## Remote Git checkouts

Each remote is normalized and cached once per remote + branch under:

```text
<HERMES_HOME>/references/repos/<host>/<repository-path>[@<branch>]
```

For example, `Effect-TS/effect` on branch `main` is stored at `~/.hermes/references/repos/github.com/Effect-TS/effect@main`. Without an explicit branch the default branch is checked out and the `@<branch>` suffix is omitted.

Missing checkouts are cloned on first use (when attached with `@ref:` or through `hermes references sync`). Existing checkouts are reused; run `hermes references sync <alias>` (or `hermes references sync` for all) to fetch and reset to the configured branch. Clone and refresh failures never stop other references from loading.

## Attaching a reference

Use `@ref:<alias>` in a message:

```text
Read the attached docs reference and summarize api/authentication.md.

@ref:docs
```

The expansion attaches a directory listing of the reference root (bounded like `@folder:`, with the resolved path and the configured description). References do not grant extra tool permissions — the agent still reads files with its normal tools. Credential files and directories blocked for `@file:`/`@folder:` remain blocked.

References are expanded on the CLI and messaging gateway surfaces, where other context references run. See [Context References](./context-references).

## CLI

```bash
# Local directory (relative paths resolve from your current directory)
hermes references add docs --path ../product-docs --description "Product behavior and terminology"

# Remote repository with an explicit branch
hermes references add effect --repository Effect-TS/effect --branch main

hermes references list
hermes references show effect
hermes references sync effect
hermes references remove docs
```

`list` and `show` accept `--json`; `sync` accepts `--json` and `--timeout N` (seconds per Git command, default 120). `add --force` replaces an existing alias.
