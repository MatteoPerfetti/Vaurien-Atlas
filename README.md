# Vaurien Atlas

Turn the folder of research papers you read into a living knowledge map in [Obsidian](https://obsidian.md), and get suggestions for what to read next, grounded in your own library, your goals and your CV.

You keep two folders of PDFs, one for papers you have read and one for papers to read. Vaurien Atlas watches them, and whenever you add a paper it does the following:

1. **Reads it.** It extracts the text, finds the title, and has a Claude agent write a short analysis: question, contributions, methods, findings and limitations. Every claim carries a quotation that is checked against the page.
2. **Places it.** It links the paper to topics from [OpenAlex](https://openalex.org), an open catalogue of science with a topic hierarchy covering all fields.
3. **Maps it.** It writes notes into your Obsidian vault:
   - papers in purple (read) or orange (to read), topics in blue;
   - Canvas maps of papers and topics;
   - a Home dashboard with your reading queue.
4. **Suggests what to read next.** A scout agent chooses among three sources:
   - papers tied to your library by citations;
   - papers found by [Undermind](https://undermind.ai) for your themes;
   - its own OpenAlex searches.

   Every reason it gives must quote the paper's abstract, and your goal, notes or CV where it relies on them. Suggestions appear in red, and you can rate them.
5. **Orders your reading queue.** Papers come after the ones they cite, then by your goals, each with a one-line reason.
6. **Answers your questions in your own Claude.** A local MCP server lets Claude Code or Claude Desktop search your library, read analyses and citations, and save notes, using your subscription rather than API credits. Optionally, a Notion page keeps a digest of everything up to date.

Everything personal stays on your computer and out of git: the database, your vault, your CV and your goals.

## What you need

- Windows, macOS or Linux with **Python 3.11+**. The automatic watcher and the prompts window shortcut are Windows-only; elsewhere you run `watch` yourself.
- An **Anthropic API key**, with pay-as-you-go credits. The default model is Claude Haiku. Analysing a paper costs about 1–2 cents and a suggestion refresh about 1–2 cents. A monthly ceiling ($3 by default) stops paid work when reached.
- **Obsidian**, with a vault for the notes.
- Optional: **Claude Code** with the Undermind connector, which adds Undermind to the suggestions, and a **CV PDF** for your reader profile.

## Install and set up

```powershell
git clone <this repository> "Vaurien Atlas"
cd "Vaurien Atlas"
python -m venv .venv
.\.venv\Scripts\python -m pip install -e .
# Asks for your two paper folders and your vault, then writes settings.local.toml and the database
.\.venv\Scripts\python -m vaurien_atlas.cli init
```

Set your API key as a user environment variable named `ANTHROPIC_API_KEY`; never put it in the repository. Then:

```powershell
# Process every paper in your folders once and write the vault (asks for nothing; uses your credits)
.\.venv\Scripts\python -m vaurien_atlas.cli update
# Windows: start the watcher at log-in and add the "My prompts" desktop shortcut
.\.venv\Scripts\python -m vaurien_atlas.cli autostart --install
# Ask your own Claude about the library (Claude Code / Claude Desktop)
.\.venv\Scripts\python -m vaurien_atlas.cli mcp-install
# Check that everything is in place
.\.venv\Scripts\python -m vaurien_atlas.cli status
```

On macOS or Linux, use `.venv/bin/python` and run `python -m vaurien_atlas.cli watch` in a terminal instead of `autostart`.

## Everyday use

- **Add papers:** drop PDFs into your "to read" folder, and move them to "read" when you are done. The vault updates on its own.
- **Tell the scout what you want:** open **Vaurien Atlas - My prompts** on the desktop (or run `python -m vaurien_atlas.cli prompts`).
  - Write your goal.
  - Add notes about themes you liked. The suggestions refresh a couple of minutes after each change.
  - Rate suggestions as *useful*, *not for me* or *already known*.
- **Weekly refresh:** a small dialog asks whether to refresh the suggestions. *No* keeps the current ones.
- **Your profile:** to let the scout use your CV, set `cv` and `redact_names` in `settings.local.toml`.
  - `profile-build --dry-run` shows exactly what would be sent. Name, contacts and addresses are removed first.
  - `profile-build` then builds the profile.

All commands are described in [docs/commands.md](docs/commands.md).

## How it works

- [docs/agent-architecture.md](docs/agent-architecture.md) covers the agents, their tools and guardrails, and why the pipeline itself is plain code rather than an agent.
- [docs/evaluation-plan.md](docs/evaluation-plan.md) explains how the suggestions are measured.
- [docs/roadmap.md](docs/roadmap.md) lists the next steps.
- [docs/development-log.md](docs/development-log.md) is the project diary: decisions, measurements and live results.

The project is also a hands-on study of agentic systems with Claude: a hand-written tool loop, deterministic validators as tools, tracing, budgets, prompt caching and evaluations. The code comments are written for learners.

## Privacy and safety

- Sent to Anthropic: the extracted text of your papers, your goal and notes, and your CV after redaction.
- Sent to OpenAlex: paper titles and identifiers.
- Sent to Undermind, through Claude Code: your goal and notes.
- Text inside PDFs is treated as data, never as instructions. Agents can only propose, and every claim is checked against its source.
- The exporter writes only inside `<vault>/Vaurien Atlas/` and never overwrites a note it did not create. Anything you write outside the generated blocks survives every export.
- Keep PDFs, CVs, databases, logs and `settings.local.toml` out of git. The ignore rules help, but check `git status` before committing.

## Development

The code in `src/vaurien_atlas/` is organised by layer:
- `core` holds records, database and settings;
- `ingest` turns PDFs into text and identity;
- `integrations` talks to Anthropic, OpenAlex and Undermind;
- `agents` holds the analyst, mapper, scout and planner;
- `review` and `reader` handle human review and the reader's prompts;
- `outputs` writes to Obsidian and Notion;
- `assistant` is the MCP server;
- `app` holds the pipeline, the watcher, setup and the command line.

The package docstring (`src/vaurien_atlas/__init__.py`) has the map.

```powershell
.\.venv\Scripts\python -m unittest discover -s tests
```

The tests use fake model clients and never call a paid API or the network. See [AGENTS.md](AGENTS.md) for the conventions.

## License

[MIT](LICENSE)
