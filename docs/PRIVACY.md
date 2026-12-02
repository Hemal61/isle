# Privacy

iClaude is built to keep your work on your Mac.

## Stays on your Mac, always

- Your messages, iClaude's replies, and every tool call and result
- Chats, memory, rules, skills, attachments and their extracted text
- Token statistics and routing decisions
- Settings, and secrets (in the macOS Keychain)
- The models themselves, and everything they compute

iClaude has no telemetry, analytics or crash reporting, and no account.

## Goes online only when you ask

| Action | Where it connects | When |
| --- | --- | --- |
| Download a model | huggingface.co | When you click Download or Resume |
| Enable image understanding | PyPI, via `uv` | When you click it |
| Browse more connectors | registry.modelcontextprotocol.io | When you click Search |
| Remote MCP connectors (GitHub, Notion, …) | That service | After you add one, turn it on, and sign in |
| Fetch tool, Shopify Dev, other connectors that read the web | The page or service | When the model uses them; they're marked "uses web" |
| Check Claude updates | Anthropic's public release notes | When you click it |
| Sign-in pages | The service's sign-in site, in your browser | When you click Sign in |

Remote servers must use HTTPS. Sign-in tokens are stored in the Keychain and sent only to the service that issued them.

## What other apps can see

iClaude's local server only answers this Mac, and only with a key made fresh at each launch. Websites can't reach it.

To spot models shared with other apps, iClaude reads process and connection lists (`ps`, `lsof`). It doesn't read those apps' data.

## Deleting your data

Quit iClaude, then delete `~/Library/Application Support/iClaude`. Remove Keychain items named "iClaude" in Keychain Access. Models live in `~/.cache/huggingface/hub`.
