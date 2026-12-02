# Security model

iClaude runs an AI agent that can read files, run commands and call tools on your Mac. This page describes what it protects against, how, and what it doesn't.

## Threat model

| Threat | Protection |
| --- | --- |
| A web page you visit tries to drive iClaude's local API (CSRF, DNS rebinding) | Server binds `127.0.0.1` only; every request's `Host` must be a loopback name; a browser `Origin` must be iClaude's own; `/api` needs a random per-launch token |
| Another local app tries to use the API | The token is only handed to the window iClaude opens (URL fragment, never sent to servers) and kept in a `0600` file for the launcher |
| The model is tricked by content (prompt injection) from files, web pages or remote tools | Remote MCP results are wrapped as untrusted; every write or command is checked by the permission mode; destructive commands always ask |
| A destructive command (`rm`, `sudo`, `git reset --hard`, installs, …) | Always asks, in every mode, including Auto |
| Shell commands escaping the working folder | macOS `sandbox-exec` profile: commands may only write inside the chat's folder |
| Leaked secrets (API keys, tokens) via files, backups, logs or screenshots | Secrets live in the macOS Keychain; `config.json` holds only `keychain:` references; the UI shows `••••••` |
| A malicious or compromised MCP server | New servers start off and must be reviewed; local servers get a minimal environment (`PATH`, `HOME` and their own env); per-tool Ask / Allow / Off; remote tools ask by default unless read-only |
| A tool that changes its description after you approved it ("rug pull", tool poisoning) | Tool pinning: a fingerprint of each tool's name, description and schema is saved on approval; new or changed tools are switched off and flagged |
| OAuth token theft or misuse | OAuth 2.1 with PKCE S256, a checked one-time `state`, the `resource` indicator, loopback redirect only, HTTPS only, tokens sent only to the server they were issued for, refresh in the Keychain, Sign out deletes them |
| A self-update that breaks the app or weakens safety | Built on a separate branch, tested before Apply; security files need a second confirmation; removing destructive-command patterns is refused; automatic rollback if it doesn't start; Undo |
| iClaude disturbing other apps | Never stops, unloads or signals a process it didn't start; asks before sharing another app's model or loading when memory is tight |
| Attachments carrying programs | 25 MB limit; executables and installers are refused by extension and file signature; paths outside the chat folder are refused |

## Not protected against

- Malware already running as your user account. It can read the Keychain items `security` can read, and the session-token file.
- A model that is persuaded to do something harmful **inside** its working folder in **Auto** permission mode. Use **Ask** mode for untrusted content.
- Content you approve: an approval is your decision.

## Details

- **Keychain:** service `iClaude`, one item per secret. Values are written through `security -i` on stdin, hex-encoded with `-X`, so they never appear in `ps`. Reads use `find-generic-password -w`.
- **Request guard** (`server.py`): checks the `Host` header, then the `Origin`, then the token (`X-iClaude-Token` header or `HttpOnly`, `SameSite=Strict` cookie, compared in constant time). It also sends `X-Content-Type-Options: nosniff`, `Referrer-Policy: no-referrer` and `X-Frame-Options: SAMEORIGIN`.
- **Permission modes** (`permissions.py`): `ask` (every write or command), `auto` (allowed inside the working folder), `readonly` (only tools that look). Destructive commands and writes outside the folder always ask.
- **MCP:** remote URLs must be HTTPS (loopback is the exception), with no redirects on MCP connections. A legacy SSE endpoint must be on the same origin. Tool output is capped at 40,000 characters, with a 120-second timeout.
- **Self-update protected paths:** `permissions.py`, `tools/shell.py`, `secrets_store.py`, `mcp_auth.py`, `mcp_secrets.py`, `app.py`, `selfupdate.py`, `launcher/`, and the request guard in `server.py`.

## Reporting a problem

This is a private project. Open an issue in the private repository, or tell Hemal directly.
