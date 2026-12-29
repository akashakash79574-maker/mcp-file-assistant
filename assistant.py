"""Part 3: AI File Assistant (AI Model + MCP Client + MCP Server).

Connects to server.py over stdio, discovers its MCP tools automatically,
and lets an AI model decide which tools to call to answer your requests.

By default this uses local Ollama (qwen2.5:3b) with zero API key required.
You can switch to OpenAI, Gemini, Groq, or any OpenAI-compatible API via .env.

Usage:
    python assistant.py                                # Interactive chat
    python assistant.py "List files in my workspace"   # Single prompt
"""

import asyncio
import json
import os
import sys
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any

from dotenv import load_dotenv
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

load_dotenv()

SERVER_SCRIPT = Path(__file__).parent / "server.py"

LLM_BASE_URL = os.getenv("LLM_BASE_URL", "http://localhost:11434/v1").rstrip("/")
LLM_MODEL = os.getenv("LLM_MODEL", "qwen2.5:3b")
LLM_API_KEY = os.getenv("LLM_API_KEY", "ollama")

MAX_TOOL_ROUNDS = 6

SYSTEM_PROMPT = (
    "You are a helpful AI File Assistant working inside a sandboxed 'workspace' folder. "
    "Use the provided tools whenever you need to inspect, search, create, update, or delete files. "
    "Always use relative paths inside the workspace (for example 'notes.md', not absolute paths). "
    "Keep final replies concise and clearly report what you did."
)


def mcp_tool_to_openai_tool(tool: Any) -> dict[str, Any]:
    """Convert an MCP Tool definition into the OpenAI function-calling schema."""
    return {
        "type": "function",
        "function": {
            "name": tool.name,
            "description": tool.description or "",
            "parameters": tool.input_schema or {"type": "object", "properties": {}},
        },
    }


def format_tool_result(result: Any) -> str:
    """Convert an MCP CallToolResult into plain text for the AI model."""
    parts: list[str] = []
    for block in result.content:
        text = getattr(block, "text", None)
        parts.append(text if text is not None else str(block))
    text_out = "\n".join(parts) if parts else "(empty result)"
    return f"ERROR: {text_out}" if result.is_error else text_out


def call_chat_completion(
    messages: list[dict[str, Any]],
    tools: list[dict[str, Any]],
) -> dict[str, Any]:
    """Send a chat completion request to any OpenAI-compatible HTTP endpoint."""
    url = f"{LLM_BASE_URL}/chat/completions"
    payload: dict[str, Any] = {
        "model": LLM_MODEL,
        "messages": messages,
        "tools": tools,
        "stream": False,
    }
    data = json.dumps(payload).encode("utf-8")

    headers = {"Content-Type": "application/json"}
    if LLM_API_KEY:
        headers["Authorization"] = f"Bearer {LLM_API_KEY}"

    req = urllib.request.Request(url, data=data, headers=headers, method="POST")
    try:
        with urllib.request.urlopen(req, timeout=120) as resp:
            return json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        detail = exc.read().decode("utf-8", errors="replace")
        raise RuntimeError(f"LLM API HTTP {exc.code}: {detail}") from exc
    except urllib.error.URLError as exc:
        raise RuntimeError(
            f"Could not reach LLM endpoint at {url} ({exc.reason}). "
            "If using Ollama, make sure Ollama is running (`ollama serve`)."
        ) from exc


async def run_turn(
    session: ClientSession,
    messages: list[dict[str, Any]],
    openai_tools: list[dict[str, Any]],
    user_input: str,
) -> str:
    """Process one user prompt, running MCP tool calls until the AI returns a final reply."""
    messages.append({"role": "user", "content": user_input})

    for _ in range(MAX_TOOL_ROUNDS):
        response = await asyncio.to_thread(call_chat_completion, messages, openai_tools)
        assistant_msg = response["choices"][0]["message"]
        tool_calls = assistant_msg.get("tool_calls") or []

        if not tool_calls:
            reply = assistant_msg.get("content") or "(no response)"
            messages.append({"role": "assistant", "content": reply})
            return reply

        # Record the assistant's tool-call request before sending tool outputs.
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

            print(f"  [tool call] {tool_name}({json.dumps(args)})")
            try:
                result = await session.call_tool(tool_name, args)
                tool_output = format_tool_result(result)
            except Exception as exc:  # noqa: BLE001
                tool_output = f"ERROR: {exc}"

            messages.append(
                {
                    "role": "tool",
                    "tool_call_id": call.get("id", tool_name),
                    "name": tool_name,
                    "content": tool_output,
                }
            )

    return "Stopped after reaching the maximum number of tool-call rounds."


async def main() -> None:
    single_prompt = " ".join(sys.argv[1:]).strip()

    server_params = StdioServerParameters(
        command=sys.executable,
        args=[str(SERVER_SCRIPT)],
    )

    async with stdio_client(server_params) as (read, write):
        async with ClientSession(read, write) as session:
            await session.initialize()
            mcp_tools = (await session.list_tools()).tools
            openai_tools = [mcp_tool_to_openai_tool(t) for t in mcp_tools]

            messages: list[dict[str, Any]] = [{"role": "system", "content": SYSTEM_PROMPT}]

            if single_prompt:
                reply = await run_turn(session, messages, openai_tools, single_prompt)
                print(f"\nAssistant:\n{reply}")
                return

            print("AI File Assistant ready!")
            print(f"Model: {LLM_MODEL} ({LLM_BASE_URL})")
            print(f"Loaded {len(openai_tools)} MCP tools: {[t.name for t in mcp_tools]}")
            print("Type 'quit' to exit.\n")

            while True:
                try:
                    user_input = input("You> ").strip()
                except (EOFError, KeyboardInterrupt):
                    print()
                    break

                if not user_input:
                    continue
                if user_input.lower() in {"quit", "exit"}:
                    break

                try:
                    reply = await run_turn(session, messages, openai_tools, user_input)
                    print(f"\nAssistant> {reply}\n")
                except RuntimeError as exc:
                    print(f"\n[ERROR] {exc}\n")


if __name__ == "__main__":
    asyncio.run(main())
