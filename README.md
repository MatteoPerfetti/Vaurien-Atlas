# Vaurien Atlas

Turn the folder of research papers you read into a living knowledge map in [Obsidian](https://obsidian.md), and get suggestions for what to read next, grounded in your own library, your goals and your CV.

You keep two folders of PDFs, one for papers you have read and one for papers to read. Vaurien Atlas watches them, and whenever you add a paper it does the following:

1. **Reads it.** It extracts the text, finds the title, and has a Claude agent write a short analysis: question, contributions, methods, findings and limitations. Every claim carries a quotation that is checked against the page.
2. **Places it.** It links the paper to topics from [OpenAlex](https://openalex.org), an open catalogue of science with a topic hierarchy covering all fields. It also finds which of your papers cite each other.
3. **Maps it.** It writes notes into your Obsidian vault:
   - papers in purple (read) or orange (to read), topics in blue;
   - Canvas maps of papers and topics, with citation arrows;
   - a Home dashboard with your reading order.
4. **Suggests what to read next.** A scout agent chooses among three sources:
   - papers tied to your library by citations;
   - papers found by [Undermind](https://undermind.ai) for your themes;
   - its own OpenAlex searches.

   Every reason it gives must quote the paper's abstract, and your goal, notes or CV where it relies on them. Suggestions appear in red, and you can rate them.
5. **Orders your reading queue.** Papers come after the ones they cite, then by your goals, each with a one-line reason.
6. **Answers your questions in your own AI assistant.** A local MCP server lets Claude Code, Claude Desktop or OpenAI's Codex CLI search your library, read analyses and citations, and save notes. Optionally, a Notion page keeps a digest of everything up to date.

Everything personal stays on your computer and out of git: the database, your vault, your CV and your goals.

## What you need

- **Python 3.11 or newer** on Windows, macOS or Linux.
  - The automatic watcher at log-in, the weekly dialog and the desktop shortcut are Windows-only. Elsewhere you run `watch` in a terminal.
  - The prompts window uses tkinter, which is included in the python.org installers. On Linux, install it if missing, for example `sudo apt install python3-tk`.
- **Obsidian**, with a vault for the notes.
- **An Anthropic API key** from [console.anthropic.com](https://console.anthropic.com), with pay-as-you-go credits. It powers the analyses, suggestions, reading order and CV profile.
  - A Claude Pro or Max subscription does **not** include API credits; the two are billed separately.
  - The default model is Claude Haiku. A paper analysis costs about 1–2 cents, and a suggestion refresh about 1–2 cents.
  - A monthly ceiling ($3 by default) stops paid work when reached.
  - Without a key, the free part still works; see below.
- **Optional:**
  - an AI assistant for asking questions about your library;
  - Undermind and Notion connectors;
  - a CV in PDF for your reader profile.

  See "Which features need what" below.

## Install and set up

```powershell
git clone https://github.com/MatteoPerfetti/Vaurien-Atlas.git "Vaurien Atlas"
cd "Vaurien Atlas"
python -m venv .venv
.\.venv\Scripts\python -m pip install -e .
# Asks for your two paper folders and your vault, then writes settings.local.toml and the database
.\.venv\Scripts\python -m vaurien_atlas.cli init
```

On Windows, clone into a short path such as `C:\Projects\Vaurien Atlas`. A few files of the `anthropic` package have very long names, and the install fails in deeply nested folders unless [long paths are enabled](https://pip.pypa.io/warnings/enable-long-paths).

Set your API key as a user environment variable, then open a **new** terminal so it is visible. Never put the key in the repository.

```powershell
setx ANTHROPIC_API_KEY "sk-ant-..."
```

Then:

```powershell
# See what would be processed and what has been spent this month (free)
.\.venv\Scripts\python -m vaurien_atlas.cli update --dry-run
# Process every paper in your folders once and write the vault (uses your credits)
.\.venv\Scripts\python -m vaurien_atlas.cli update
# Windows: start the watcher at log-in and add the "My prompts" desktop shortcut
.\.venv\Scripts\python -m vaurien_atlas.cli autostart --install
# Optional: ask your own Claude about the library (registers the MCP server in Claude Code / Claude Desktop)
.\.venv\Scripts\python -m vaurien_atlas.cli mcp-install
# Check that everything is in place
.\.venv\Scripts\python -m vaurien_atlas.cli status
```

On macOS or Linux, use `.venv/bin/python` instead of `.\.venv\Scripts\python`, and run `python -m vaurien_atlas.cli watch` in a terminal instead of `autostart`.

## Everyday use

- **Add papers:** drop PDFs into your "to read" folder, and move them to "read" when you are done. The vault updates on its own.
- **Tell the scout what you want:** open **Vaurien Atlas - My prompts** on the desktop (or run `python -m vaurien_atlas.cli prompts`).
  - Write your goal.
  - Add notes about themes you liked. The suggestions refresh a couple of minutes after each change.
  - In the **Rate suggestions** tab, rate suggestions as *useful*, *not for me* or *already known*.
- **Weekly refresh:** a small dialog asks whether to refresh the suggestions. *No* keeps the current ones.
- **Your profile:** to let the scout use your CV, set `cv` and `redact_names` in `settings.local.toml`.
  - `profile-build --dry-run` shows exactly what would be sent. Name, contacts and addresses are removed first.
  - `profile-build` then builds the profile.

All commands are described in [docs/commands.md](docs/commands.md).

## Which features need what

| Feature | What it needs |
|---|---|
| Import, text, OpenAlex topics and titles, citations between papers, Obsidian vault and maps | Nothing paid (an internet connection for OpenAlex) |
| Paper analyses, readable titles from page 1, reading order, suggestions, CV profile | Anthropic API key (pay-as-you-go credits) |
| Asking questions about your library in an assistant | Claude Code or Claude Desktop (Claude subscription), or Codex CLI (ChatGPT plan) |
| Undermind as a source of suggestions | Claude Code, an Undermind account and the Undermind connector on claude.ai |
| A Notion page kept up to date | Claude Code and the Notion connector on claude.ai |

Undermind and Notion are reached through Claude Code running in the background (`claude -p`) with only their tools allowed, on your Claude login. If Claude Code is missing, suggestions simply come without Undermind, and the Notion page is not updated.

### If you use ChatGPT instead of Claude

- **Asking questions:** OpenAI's Codex CLI, included in ChatGPT plans, can use the same local MCP server:

  ```powershell
  codex mcp add vaurien-atlas -- "C:\Projects\Vaurien Atlas\.venv\Scripts\python.exe" -m vaurien_atlas.mcp_server
  ```

  The same can be written by hand in `~/.codex/config.toml`:

  ```toml
  [mcp_servers.vaurien-atlas]
  command = "C:/Projects/Vaurien Atlas/.venv/Scripts/python.exe"
  args = ["-m", "vaurien_atlas.mcp_server"]
  ```

  Then ask in Codex, for example "Using vaurien-atlas, which paper should I read next and why?".
- **ChatGPT in the browser or the app** only connects to remote MCP servers over HTTPS. Exposing your local library to the internet through a tunnel is possible but not recommended.
- **Analyses and suggestions** still use Claude through the Anthropic API (key needed); there is no OpenAI model option.
- **Undermind and the Notion page** need Claude Code (see above); without it, use the Obsidian vault.

### Without any AI subscription

- **With an API key only**, everything works except asking questions in an assistant, Undermind and the Notion page: the vault, analyses, reading order, suggestions (from citations and the scout's own OpenAlex searches) and the CV profile. Your library is still fully readable in Obsidian.
- **Without an API key either**, run the free mode. Papers are imported, linked to OpenAlex (topics, titles, years), connected by citations and written to the vault with their maps. There are no analyses, suggestions or reading order, and no model is ever called.

  ```powershell
  .\.venv\Scripts\python -m vaurien_atlas.cli update --no-analysis
  .\.venv\Scripts\python -m vaurien_atlas.cli autostart --install --no-analysis   # Windows watcher in free mode
  ```

## How it works

- [docs/agent-architecture.md](docs/agent-architecture.md) covers the agents, their tools and guardrails, and why the pipeline itself is plain code rather than an agent.
- [docs/evaluation-plan.md](docs/evaluation-plan.md) explains how the suggestions are measured.
- [docs/roadmap.md](docs/roadmap.md) lists the next steps.
- [docs/development-log.md](docs/development-log.md) is the project diary: decisions, measurements and live results.

The project is also a hands-on study of agentic systems with Claude: a hand-written tool loop, deterministic validators as tools, tracing, budgets, prompt caching and evaluations. The code comments are written for learners.

## Privacy and safety

- **Sent to Anthropic:** the extracted text of your papers, your goal and notes, and your CV after redaction.
- **Sent to OpenAlex:** paper titles and identifiers.
- **Sent to Undermind and Notion, through Claude Code (only if you use them):** your goal and notes to Undermind; a digest of the library to Notion (titles, short analysis lines, reading order, suggestions, goal and notes, but not your CV profile).
- **Seen by your assistant:** what it reads through the MCP server when you ask about your library. That is Anthropic for Claude, OpenAI for Codex.
- **PDF text is data,** never instructions. Agents can only propose, and every claim is checked against its source.
- **Your vault is protected:** the exporter writes only inside `<vault>/Vaurien Atlas/` and never overwrites a note it did not create. Anything you write outside the generated blocks survives every export.
- **Keep private files out of git:** PDFs, CVs, databases, logs and `settings.local.toml`. The ignore rules help, but check `git status` before committing.

## Development

The code in `src/vaurien_atlas/` is organised by layer:
- `core` holds records, database and settings;
- `ingest` turns PDFs into text and identity;
- `integrations` talks to Anthropic, OpenAlex, Undermind and Claude Code;
- `agents` holds the analyst, mapper, scout and planner;
- `review` and `reader` handle human review and the reader's prompts;
- `outputs` writes to Obsidian and Notion;
- `assistant` is the MCP server;
- `app` holds the pipeline, the watcher, setup and the command line.

A module imports only from its own layer or the layers below; `tests/test_layers.py` checks this. The package docstring (`src/vaurien_atlas/__init__.py`) has the map.

```powershell
.\.venv\Scripts\python -m unittest discover -s tests
```

The tests use fake model clients and never call a paid API or the network. See [AGENTS.md](AGENTS.md) for the conventions.

## License

[MIT](LICENSE)
