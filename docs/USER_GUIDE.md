# iClaude User Guide

A task-based tour. Everything here works offline unless it says otherwise.

## 1. Your first chat

1. Click **iClaude** in the Dock. The light in the top bar turns green when the model is ready (the first start can take a minute).
2. Type in the box at the bottom and press **Enter** (**Shift+Enter** for a new line).
3. Under each reply, a small note says which model answered and why, for example *Auto → Qwen3.6-35B-A3B (tool-heavy task)*.

**Tips**

- **New chat:** **⌘K**
- **Stop iClaude mid-answer:** **Esc**, or the ■ button
- **Show or hide the sidebar:** **⌘\\**

## 2. Let it work on your files

Every chat has a **working folder**, shown under the title. iClaude can read anything you point it at, but it only writes inside that folder unless you approve otherwise.

<img src="screenshots/chat.jpg" width="720" alt="A chat where iClaude reads a file, edits it with a diff and runs tests">

Choose how much it asks, in the top bar:

| Mode | What it does |
| --- | --- |
| **Ask every time** | Asks before every change or command |
| **Auto in folder** | Works freely inside the working folder; asks for anything else |
| **Read-only** | Only looks |

Destructive actions (deleting, `sudo`, installs, force pushes) **always** ask, in every mode.

Each tool step appears as a card. Click it to see the input, the output and, for edits, the diff.

## 3. Choose how hard it works

The **effort** menu beside Send:

| Level | Thinking | Steps | Self-check | Subagents |
| --- | --- | --- | --- | --- |
| Low | off | 15 | – | – |
| Medium | ~1K tokens | 30 | – | 1 |
| High | ~4K tokens | 50 | yes | 2 |
| Max | ~16K tokens | 100 | yes | 4 |

## 4. Pick a model, or let Auto pick

Click the model chip (it says **Auto**).

<img src="screenshots/models.jpg" width="720" alt="The model picker with Auto, memory and fit badges">

- **Auto** picks per task and loads or unloads models as needed. You can use it per chat or make it the default.
- To use one model in a chat, click **Use in this chat** on that model.
- Fit badges:

  | Badge | Meaning |
  | --- | --- |
  | **fits** | It will load |
  | **tight** | It will load, but only after you confirm |
  | **won't fit** | It's blocked; the line under it says what to try |
  | **loaded** | Already in memory, for example in Pattern Tutor |

- **Models in memory** shows what's loaded, busy or idle. Idle models can be unloaded with one click.
- **Recommended downloads:** click **Download** only on a fast, unmetered connection. A paused download shows **Resume**.

If another app already has a model loaded, iClaude shows a pop-up first. You can **Share it**, **Wait**, **Use a smaller model** or **Cancel**, and tick **Remember for this app**.

## 5. Attach pictures and documents

Paste (**⌘V**), drag in, or click 📎. Each chip shows the file size and roughly how many tokens it uses. It turns amber if it would fill more than 60% of the context.

- **PDFs, Word, RTF, HTML:** the text is extracted on your Mac.
- **Pictures:** the text in them is read on your Mac (OCR). A model that can see gets the picture itself. If none is available, iClaude says so.
- **Large files:** they aren't pasted into the conversation; iClaude reads them in parts.

## 6. Add tools (connectors)

Open **🧩 Connectors** and click **Add** on what you need. Every entry links to its official source.

<img src="screenshots/connectors.jpg" width="720" alt="The Connectors catalog">

New connectors start **off**. Open **🔌 MCP**, check the command or web address under **Review and turn on**, then turn it on. Services like GitHub or Notion ask you to **Sign in** in your browser.

In the tool list, set each tool to **Always ask**, **Allow** or **Off**. Remote tools ask by default.

## 7. Rules and skills

Open **📚 Skills**.

- **Rules** are always followed. Write global rules, or rules for the current project. iClaude also reads `CLAUDE.md`, `AGENTS.md` and `.iclaude/rules.md` from the working folder. The **Rules** chip under the chat title shows which apply.
- **Skills** are instructions iClaude loads when a task matches. Create one, or **Import from ~/.claude/skills**.

## 8. Continue a conversation from Claude

Out of Claude usage? Open **↪ From Claude**:

- **Paste:** click **Copy handoff prompt**, send it to Claude, and paste Claude's answer here.
- **claude.ai export:** in claude.ai, go to Settings → Privacy → Export data, then choose the zip.
- **Claude Code:** click **List my Claude Code sessions** and pick one.

iClaude starts a new chat with a summary of where things stand, saves the full transcript as a file, and carries on.

## 9. Long tasks

When the context ring (top bar) passes 75%, iClaude summarizes older messages into one updated summary and keeps going. A **Context refreshed** line appears in the chat; click it to read the summary. **Refresh** starts a clean context but keeps your memory and rules.

## 10. Statistics

**📊 Stats** shows tokens per day, by model, chat and effort, its speed, and Auto's routing decisions.

<img src="screenshots/stats.jpg" width="720" alt="Token statistics">

## 11. Improve iClaude itself

Click **✨ Improve** and describe a change, for example *"make the Send button say Go"*.

1. iClaude works on a separate copy of its own code.
2. When it's done, click **Check & prepare update**. It runs the tests and a test start.
3. Read the **Update ready** card: a summary, the diff and the results. **Apply** only works if every check passed.
4. Click **Restart to finish**. If the new version doesn't start, iClaude goes back to the previous version on its own.

To undo an update, use **⚙ Settings → Undo last update**.

## 12. Settings and data

- **⚙ Settings** holds the theme, memory, update history, remembered model-sharing choices, the full configuration, and **Quit iClaude**.
- Your data lives in `~/Library/Application Support/iClaude`, never in the app folder. Backups are made automatically.
