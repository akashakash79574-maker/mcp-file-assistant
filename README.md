# AI File Assistant using MCP

A beginner-friendly Python project built with the official **MCP Python SDK (`mcp 2.4.1`)** demonstrating all three parts of an MCP application — plus a deployed web interface on **Vercel**.

**Live Demo:** https://mcp-file-assistant.vercel.app *(protected by Vercel Authentication)*

## Architecture

1. **MCP Server ([server.py](server.py))** — exposes 7 sandboxed file tools inside `workspace/` over `stdio` (or seeds `/tmp/mcp_workspace` automatically on Vercel).
2. **MCP Client ([client.py](client.py))** — connects directly to `server.py` (no AI needed) to inspect and invoke tools.
3. **AI Assistant ([assistant.py](assistant.py))** — connects an AI model (default: local **Ollama `qwen2.5:3b`**) to the MCP client so natural language turns into tool calls.
4. **Vercel Web App ([api/index.py](api/index.py) + [public/index.html](public/index.html))** — Starlette serverless API and dark web UI exposing all 7 MCP tools in the browser.

## Project Structure

```text
mcp_file_assistant/
├── api/
│   └── index.py         # Vercel serverless API wrapping server.mcp
├── public/
│   └── index.html       # Web UI (Chat, File Editor, MCP Tools Inspector)
├── workspace/           # Sandboxed folder for local file operations
│   ├── notes.md
│   ├── todo.txt
│   └── welcome.txt
├── server.py            # Part 1: MCP server (7 file tools)
├── client.py            # Part 2: Standalone MCP client (demo + interactive)
├── assistant.py         # Part 3: Local AI model + MCP client loop
├── .env.example         # Optional AI provider configuration
├── .gitignore
├── .vercelignore
├── vercel.json          # Rewrites /api/* -> /api/index.py?__route=*
├── requirements.txt     # Python dependencies
└── README.md
```

## Available MCP Tools (`server.py`)

| Tool | Purpose |
| --- | --- |
| `list_files(subfolder="")` | List files and folders inside `workspace/` |
| `read_file(path)` | Read a UTF-8 text file (up to 2 MB) |
| `write_file(path, content)` | Create or overwrite a text file (creates parent folders) |
| `append_file(path, content)` | Append text to a file (creates it if missing) |
| `delete_file(path)` | Delete a single file inside `workspace/` |
| `create_folder(path)` | Create a folder (and parent folders) |
| `search_files(query, subfolder="")` | Case-insensitive search across filenames and file contents |

Every path is validated with `Path.resolve()` + `is_relative_to(WORKSPACE_DIR)` so requests like `../server.py` cannot escape `workspace/`.

## Quick Start (Local / PowerShell)

```powershell
python -m venv .venv
.venv\Scripts\Activate.ps1
pip install -r requirements.txt

# 1. Automated MCP client walkthrough (no AI required)
python client.py --demo

# 2. Interactive MCP client (no AI required)
python client.py

# 3. Full AI File Assistant (defaults to local Ollama qwen2.5:3b)
python assistant.py

# 4. Single prompt
python assistant.py "List the files in my workspace and read notes.md"
```

To use OpenAI, Gemini, or another OpenAI-compatible API, copy `.env.example` to `.env` and set `LLM_BASE_URL`, `LLM_MODEL`, and `LLM_API_KEY`.

## Cloud Deployment (Vercel)

```powershell
vercel deploy --prod --yes
```

- On Vercel, the serverless filesystem is ephemeral (`/tmp/mcp_workspace` resets on cold starts).
- Without `LLM_API_KEY`, the web app uses a built-in natural-language router so all 7 MCP tools work immediately. Set `LLM_BASE_URL`, `LLM_MODEL`, and `LLM_API_KEY` in Vercel Environment Variables to connect a live cloud LLM.

## Note on `mcp` 2.x

This project uses the **`mcp` 2.x** API (`from mcp.server.mcpserver import MCPServer`), where `FastMCP` from v1 was renamed to `MCPServer`, `Tool.input_schema` and `CallToolResult.is_error` use snake_case, and expected errors raise `ToolError`.
