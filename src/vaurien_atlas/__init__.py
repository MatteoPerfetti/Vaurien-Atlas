"""Vaurien Atlas: a research library that turns paper folders into an Obsidian map, with agents.

The code is organised by layer; a module should import only from its own layer or the layers below:

    app/           orchestration and entry points: pipeline, updates and the watcher, setup, cli/ (one module per command group)
    outputs/       where the library is shown: obsidian/ (notes, maps, graph colours, safe writing), Notion digest
    assistant/     MCP server for the user's own Claude
    agents/        everything that calls a model (analyst, mapper, scout, planner, profile, loop, tracing)
    review/        human review of topics, links and citations
    reader/        the reader's prompts and the desktop window
    ingest/        from PDF files to text and identity
    integrations/  external services: Anthropic, OpenAlex, citations, Undermind
    core/          records, database and schema, settings

`cli.py` and `mcp_server.py` at this level are stable entry points
(`python -m vaurien_atlas.cli`, `python -m vaurien_atlas.mcp_server`) that
forward to app/ and assistant/. Model instructions are in instructions/.
"""
