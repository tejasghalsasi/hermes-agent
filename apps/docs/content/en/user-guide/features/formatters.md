---
sidebar_position: 96
title: "Formatters — Config-Driven Code Formatting"
description: "Run ruff, prettier, gofmt and any custom formatter automatically after file-tool writes, or on demand with `hermes formatter`."
---

# Formatters

Hermes has an OpenCode-style **formatter registry**: formatters declared in
`config.yaml` run automatically after host-side `write_file` / `patch` edits,
and can be listed or run manually with `hermes formatter`.

**Off by default.** With no `formatters:` entries, file writes are unchanged.

## Configuration

```yaml
formatters:
  # Enable a built-in preset by name (ruff, prettier, gofmt, rustfmt, clang-format)
  ruff: {}

  # Or define a custom formatter
  prettier:
    command: ["npx", "prettier", "--write", "{file}"]
    extensions: [".ts", ".tsx", ".json", ".css"]
    environment:
      NODE_ENV: production
    timeout: 30          # seconds, default 30

  # Disable explicitly
  gofmt: false
```

Each entry supports:

| Key | Meaning |
| --- | --- |
| `command` | Argv list (or a string split shell-style). `command` is run directly, never through a shell. Required unless the name is a built-in preset. |
| `extensions` | Extensions matched against the written path (`.py` or `py`). Required unless the name is a built-in preset. |
| `environment` | Extra environment variables merged over the inherited environment. |
| `timeout` | Seconds before the formatter is killed (default `30`). |
| `enabled` | Set `false` to disable an entry; `false` as the whole entry does the same. |

Entries are matched **in config order**; the first formatter whose `extensions`
include the file's extension runs. `{file}` in any command token is replaced by
the absolute path; when no token contains `{file}`, the path is appended as the
last argument.

## Behavior on writes

* Formatters run only on host-side file writes (local backend), after the bytes
  have landed and been verified.
* If the formatter changes the file, the final on-disk content is what the
  `lint` check, LSP baseline, recorded sha256 and returned tool result describe.
* A missing binary or a formatter that exits non-zero or times out **never fails
  the write**. The tool result carries a `formatter` object with `success`,
  `changed`, `message` / `output` so the agent can see what happened.
* No formatter configured for the extension → no `formatter` field is added.

## CLI

```bash
hermes formatter list            # configured entries + built-in presets, binary availability
hermes formatter list --json
hermes formatter which app.ts    # which formatter would handle a path
hermes formatter run a.py b.ts   # run the matching formatter(s) now; --json for machine output
```

`hermes formatter run` exits non-zero if a file was skipped (no formatter or
missing binary) or the formatter failed.

## Notes and limitations

* Formatting runs only on the local host filesystem, not on remote backends
  (Docker/SSH/Modal/Daytona), matching the LSP layer.
* Built-in presets are opt-in: naming one under `formatters:` enables it; they
  are never auto-enabled just because the binary exists.
* The V4A patch path applies formatters through `write_file`, but its
  `PatchResult` does not yet include the `formatter` metadata field (replace-mode
  `patch` and `write_file` do).
