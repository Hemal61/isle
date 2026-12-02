# Security policy

Isle runs on your Mac, reads your files and runs commands for you, so security reports are taken seriously.

## Reporting a vulnerability

Please **don't open a public issue**. Report it privately through GitHub:
**[Security → Report a vulnerability](https://github.com/Hemal61/isle/security/advisories/new)**.

Include what you found, how to reproduce it, and what an attacker could do with it. You'll get an acknowledgement within 7 days and a plan or fix as soon as practical. Credit is given in the release notes unless you'd rather stay anonymous.

## Supported versions

| Version | Supported |
|---|---|
| 0.1.x (latest) | ✅ |
| older | ❌ |

## Scope

In scope: anything that lets a web page, another app, a model output, an MCP server or a file escape what the user allowed, for example:

- driving Isle's local API without its per-launch token, or from another origin
- tool calls that write or run outside the working folder or bypass the permission mode
- leaking secrets from the Keychain, OAuth tokens or chat data
- sandbox escapes in the shell tool

Out of scope: problems that need an attacker who already controls your user account, and bugs in the models themselves.

The design and threat model are in [docs/SECURITY.md](docs/SECURITY.md).
