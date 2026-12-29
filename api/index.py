"""Vercel Serverless API wrapping our MCP File Assistant server."""

from __future__ import annotations

import asyncio
import json
import os
import re
import sys
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any

from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import JSONResponse
from starlette.routing import Route

# Ensure the project root is importable when Vercel runs api/index.py
ROOT_DIR = Path(__file__).resolve().parent.parent
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

import server as mcp_server  # noqa: E402

LLM_BASE_URL = os.getenv("LLM_BASE_URL", "").rstrip("/")
LLM_MODEL = os.getenv("LLM_MODEL", "")
LLM_API_KEY = os.getenv("LLM_API_KEY", "")
MAX_TOOL_ROUNDS = 5

SYSTEM_PROMPT = (
    "You are a helpful AI File Assistant working inside a sandboxed 'workspace' folder. "
    "Use the provided MCP tools to inspect, search, create, update, or delete files. "
    "Always use relative paths inside the workspace (e.g., 'notes.md'). "
    "Keep final replies concise and clearly report what you did."
)


def _llm_configured() -> bool:
    return bool(LLM_BASE_URL and LLM_MODEL and LLM_API_KEY)


def _format_mcp_result(result: Any) -> tuple[str, bool]:
    """Convert an MCP CallToolResult into (text, is_error)."""
    parts: list[str] = []
    for block in result.content:
        text = getattr(block, "text", None)
        parts.append(text if text is not None else str(block))
    return ("\n".join(parts) if parts else "(empty result)"), bool(result.is_error)


async def _invoke_mcp_tool(name: str, args: dict[str, Any]) -> tuple[str, bool]:
    """Execute a registered MCP tool directly via mcp.call_tool."""
    try:
        result = await mcp_server.mcp.call_tool(name, args)
        return _format_mcp_result(result)
    except Exception as exc:  # noqa: BLE001
        return str(exc), True


def _mcp_tool_to_openai_tool(tool: Any) -> dict[str, Any]:
    return {
        "type": "function",
        "function": {
            "name": tool.name,
            "description": tool.description or "",
            "parameters": tool.input_schema or {"type": "object", "properties": {}},
        },
    }


def _call_llm(messages: list[dict[str, Any]], tools: list[dict[str, Any]]) -> dict[str, Any]:
    url = f"{LLM_BASE_URL}/chat/completions"
    payload = {
        "model": LLM_MODEL,
        "messages": messages,
        "tools": tools,
        "stream": False,
    }
    req = urllib.request.Request(
        url,
        data=json.dumps(payload).encode("utf-8"),
        headers={
            "Content-Type": "application/json",
            "Authorization": f"Bearer {LLM_API_KEY}",
        },
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=60) as resp:
            return json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        detail = exc.read().decode("utf-8", errors="replace")
        raise RuntimeError(f"LLM API HTTP {exc.code}: {detail}") from exc
    except urllib.error.URLError as exc:
        raise RuntimeError(f"Could not reach LLM endpoint ({exc.reason}).") from exc


async def _run_llm_assistant(prompt: str) -> tuple[str, list[dict[str, Any]]]:
    mcp_tools = await mcp_server.mcp.list_tools()
    openai_tools = [_mcp_tool_to_openai_tool(t) for t in mcp_tools]
    messages: list[dict[str, Any]] = [
        {"role": "system", "content": SYSTEM_PROMPT},
        {"role": "user", "content": prompt},
    ]
    trace: list[dict[str, Any]] = []

    for _ in range(MAX_TOOL_ROUNDS):
        response = await asyncio.to_thread(_call_llm, messages, openai_tools)
        assistant_msg = response["choices"][0]["message"]
        tool_calls = assistant_msg.get("tool_calls") or []

        if not tool_calls:
            return (assistant_msg.get("content") or "(no response)"), trace

        messages.append(
            {
                "role": "assistant",
                "content": assistant_msg.get("content") or "",
                "tool_calls": tool_calls,
            }
        )

        for call in tool_calls:
            fn = call.get("function", {})
            tool_name = fn.get("name", "")
            raw_args = fn.get("arguments", "{}")
            if isinstance(raw_args, str):
                try:
                    args = json.loads(raw_args) if raw_args.strip() else {}
                except json.JSONDecodeError:
                    args = {}
            else:
                args = raw_args or {}

            output, is_error = await _invoke_mcp_tool(tool_name, args)
            trace.append(
                {
                    "tool": tool_name,
                    "args": args,
                    "output": output,
                    "is_error": is_error,
                }
            )
            messages.append(
                {
                    "role": "tool",
                    "tool_call_id": call.get("id", tool_name),
                    "name": tool_name,
                    "content": f"ERROR: {output}" if is_error else output,
                }
            )

    return "Reached maximum tool-call rounds.", trace


async def _run_builtin_assistant(prompt: str) -> tuple[str, list[dict[str, Any]]]:
    """Deterministic natural-language router so the web demo works without an API key."""
    text = prompt.strip()
    lower = text.lower()
    trace: list[dict[str, Any]] = []

    async def call(tool: str, args: dict[str, Any]) -> tuple[str, bool]:
        out, err = await _invoke_mcp_tool(tool, args)
        trace.append({"tool": tool, "args": args, "output": out, "is_error": err})
        return out, err

    # Create / write file: "create hello.txt with Hello world"
    m_write = re.match(
        r"(?:create|write|make)\s+(?:a\s+)?(?:file\s+)?(?:called\s+|named\s+)?['\"]?([\w./-]+)['\"]?\s+(?:with(?:\s+content|\s+text)?|containing|:)\s+(.+)$",
        text,
        flags=re.IGNORECASE | re.DOTALL,
    )
    if m_write:
        path, content = m_write.group(1), m_write.group(2).strip().strip("'\"")
        out, err = await call("write_file", {"path": path, "content": content})
        if err:
            return f"Could not write `{path}`: {out}", trace
        return f"Created `{path}` in your workspace.\n\n{out}", trace

    # Append to file: "append Hello to notes.md"
    m_append = re.match(
        r"append\s+(.+?)\s+to\s+['\"]?([\w./-]+)['\"]?$",
        text,
        flags=re.IGNORECASE | re.DOTALL,
    )
    if m_append:
        content, path = m_append.group(1).strip().strip("'\""), m_append.group(2)
        out, err = await call("append_file", {"path": path, "content": "\n" + content})
        if err:
            return f"Could not append to `{path}`: {out}", trace
        return f"Appended to `{path}`.\n\n{out}", trace

    # Create folder: "create folder docs" / "mkdir docs"
    m_folder = re.match(
        r"(?:create|make)\s+(?:a\s+)?folder\s+(?:called\s+|named\s+)?['\"]?([\w./-]+)['\"]?",
        text,
        flags=re.IGNORECASE,
    ) or re.match(r"mkdir\s+['\"]?([\w./-]+)['\"]?", text, flags=re.IGNORECASE)
    if m_folder:
        path = m_folder.group(1)
        out, err = await call("create_folder", {"path": path})
        return (f"Error: {out}" if err else out), trace

    # Delete file: "delete todo.txt" / "remove todo.txt"
    m_del = re.match(
        r"(?:delete|remove|rm)\s+(?:the\s+)?(?:file\s+)?['\"]?([\w./-]+)['\"]?",
        text,
        flags=re.IGNORECASE,
    )
    if m_del:
        path = m_del.group(1)
        out, err = await call("delete_file", {"path": path})
        return (f"Could not delete `{path}`: {out}" if err else out), trace

    # Search files: "search for Stage 2" / "find Stage 2"
    m_search = re.match(
        r"(?:search|find|grep)(?:\s+files)?(?:\s+for)?\s+['\"]?(.+?)['\"]?$",
        text,
        flags=re.IGNORECASE,
    )
    if m_search:
        query = m_search.group(1).strip()
        out, err = await call("search_files", {"query": query})
        if err:
            return f"Search error: {out}", trace
        if not out or out == "(empty result)":
            return f"No files matched `{query}`.", trace
        return f"Search matches for `{query}`:\n\n```\n{out}\n```", trace

    # Read file: "read notes.md" / "show welcome.txt" / "open todo.txt"
    m_read = re.search(
        r"(?:read|open|show|view|cat|display)\s+(?:the\s+)?(?:file\s+)?['\"]?([\w./-]+\.[\w]+)['\"]?",
        text,
        flags=re.IGNORECASE,
    )
    if m_read:
        path = m_read.group(1)
        out, err = await call("read_file", {"path": path})
        if err:
            return f"Could not read `{path}`: {out}", trace
        return f"Contents of `{path}`:\n\n```\n{out}\n```", trace

    # List files: default for list/show/workspace/files queries
    if any(k in lower for k in ["list", "files", "workspace", "folder", "ls", "dir", "what"]):
        out, err = await call("list_files", {})
        if err:
            return f"Error listing files: {out}", trace
        if not out or out == "(empty result)":
            return "Your workspace is currently empty.", trace
        items = "\n".join(f"- `{line}`" for line in out.splitlines())
        return f"Files in your workspace:\n\n{items}", trace

    return (
        "I am running in **Built-in Demo Mode** (no external LLM API key configured yet). "
        "Try natural commands like:\n\n"
        "- `List files in my workspace`\n"
        "- `Read notes.md`\n"
        "- `Search for Stage 2`\n"
        "- `Create hello.txt with Hello from Vercel!`\n"
        "- `Append New line to notes.md`\n"
        "- `Create folder docs`\n"
        "- `Delete hello.txt`\n\n"
        "To connect a full LLM, set `LLM_BASE_URL`, `LLM_MODEL`, and `LLM_API_KEY` in Vercel Environment Variables.",
        trace,
    )


async def health(request: Request) -> JSONResponse:
    tools = await mcp_server.mcp.list_tools()
    return JSONResponse(
        {
            "status": "ok",
            "server": "AI File Assistant (MCP)",
            "tool_count": len(tools),
            "storage_mode": "ephemeral_tmp" if mcp_server.IS_SERVERLESS else "local_disk",
            "ai_mode": "llm" if _llm_configured() else "builtin_demo",
            "model": LLM_MODEL if _llm_configured() else "built-in router",
        }
    )


async def list_tools_endpoint(request: Request) -> JSONResponse:
    tools = await mcp_server.mcp.list_tools()
    return JSONResponse(
        {
            "tools": [
                {
                    "name": t.name,
                    "description": t.description or "",
                    "input_schema": t.input_schema or {"type": "object", "properties": {}},
                }
                for t in tools
            ]
        }
    )


async def call_tool_endpoint(request: Request) -> JSONResponse:
    try:
        body = await request.json()
    except json.JSONDecodeError:
        return JSONResponse({"error": "Invalid JSON body."}, status_code=400)

    tool_name = body.get("name", "")
    args = body.get("args") or {}
    if not isinstance(tool_name, str) or not tool_name:
        return JSONResponse({"error": "Missing 'name' string field."}, status_code=400)
    if not isinstance(args, dict):
        return JSONResponse({"error": "'args' must be a JSON object."}, status_code=400)

    output, is_error = await _invoke_mcp_tool(tool_name, args)
    return JSONResponse(
        {"tool": tool_name, "args": args, "output": output, "is_error": is_error},
        status_code=400 if is_error else 200,
    )


async def assistant_endpoint(request: Request) -> JSONResponse:
    try:
        body = await request.json()
    except json.JSONDecodeError:
        return JSONResponse({"error": "Invalid JSON body."}, status_code=400)

    prompt = str(body.get("prompt", "")).strip()
    if not prompt:
        return JSONResponse({"error": "Prompt cannot be empty."}, status_code=400)

    try:
        if _llm_configured():
            reply, trace = await _run_llm_assistant(prompt)
            mode = f"llm ({LLM_MODEL})"
        else:
            reply, trace = await _run_builtin_assistant(prompt)
            mode = "builtin_demo"
        return JSONResponse({"reply": reply, "tool_calls": trace, "mode": mode})
    except Exception as exc:  # noqa: BLE001
        return JSONResponse({"error": str(exc)}, status_code=500)


async def dispatch(request: Request) -> JSONResponse:
    """Route both direct (/api/health) and Vercel-rewritten (?__route=health) paths."""
    raw = request.query_params.get("__route") or request.url.path
    route = raw.strip("/")
    if route.startswith("api/"):
        route = route[len("api/") :]

    method = request.method.upper()
    if route == "health" and method == "GET":
        return await health(request)
    if route == "tools" and method == "GET":
        return await list_tools_endpoint(request)
    if route == "tool" and method == "POST":
        return await call_tool_endpoint(request)
    if route == "assistant" and method == "POST":
        return await assistant_endpoint(request)

    return JSONResponse(
        {"error": "Route not found.", "route": route, "method": method},
        status_code=404,
    )


app = Starlette(
    routes=[
        Route("/{path:path}", dispatch, methods=["GET", "POST"]),
    ]
)
