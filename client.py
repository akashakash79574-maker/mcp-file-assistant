"""Part 2: Standalone MCP Client (no AI model required).

Connects to server.py over stdio so you can inspect the tools and call them directly.

Usage:
    python client.py          # Interactive mode
    python client.py --demo   # Automated end-to-end demo
"""

import asyncio
import json
import sys
from pathlib import Path
from typing import Any

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

SERVER_SCRIPT = Path(__file__).parent / "server.py"


def format_result(result: Any) -> str:
    """Extract readable text from an MCP CallToolResult."""
    parts: list[str] = []
    for block in result.content:
        text = getattr(block, "text", None)
        parts.append(text if text is not None else str(block))
    return "\n".join(parts) if parts else "(empty result)"


async def print_tools(session: ClientSession) -> None:
    response = await session.list_tools()
    print(f"\nDiscovered {len(response.tools)} tools from MCP server:")
    for tool in response.tools:
        summary = (tool.description or "").splitlines()[0]
        params = list((tool.input_schema or {}).get("properties", {}).keys())
        print(f"  - {tool.name}({', '.join(params)}): {summary}")
    print()


async def run_demo(session: ClientSession) -> None:
    await print_tools(session)

    steps: list[tuple[str, dict[str, Any]]] = [
        ("list_files", {}),
        ("read_file", {"path": "welcome.txt"}),
        ("write_file", {"path": "demo_temp.txt", "content": "Hello from client.py!\n"}),
        ("append_file", {"path": "demo_temp.txt", "content": "Second line added via MCP.\n"}),
        ("search_files", {"query": "Stage 2"}),
        ("read_file", {"path": "demo_temp.txt"}),
        ("delete_file", {"path": "demo_temp.txt"}),
        ("list_files", {}),
    ]

    for tool_name, args in steps:
        print(f"> Calling {tool_name}({json.dumps(args)})")
        result = await session.call_tool(tool_name, args)
        prefix = "[ERROR]" if result.is_error else "[OK]"
        print(f"  {prefix} {format_result(result)}\n")


async def run_interactive(session: ClientSession) -> None:
    await print_tools(session)
    print("Type a tool name and JSON arguments to test it.")
    print("Commands: 'tools' to list tools again, 'quit' to exit.\n")

    while True:
        try:
            tool_name = input("tool> ").strip()
        except (EOFError, KeyboardInterrupt):
            print()
            break

        if not tool_name:
            continue
        if tool_name.lower() in {"quit", "exit"}:
            break
        if tool_name.lower() == "tools":
            await print_tools(session)
            continue

        raw_args = input("args (JSON, blank for {}): ").strip() or "{}"
        try:
            args = json.loads(raw_args)
            if not isinstance(args, dict):
                print("[ERROR] Arguments must be a JSON object, e.g. {\"path\": \"notes.md\"}\n")
                continue
        except json.JSONDecodeError as exc:
            print(f"[ERROR] Invalid JSON: {exc}\n")
            continue

        result = await session.call_tool(tool_name, args)
        prefix = "[ERROR]" if result.is_error else "[OK]"
        print(f"{prefix}\n{format_result(result)}\n")


async def main() -> None:
    server_params = StdioServerParameters(
        command=sys.executable,
        args=[str(SERVER_SCRIPT)],
    )

    # Start server.py as a subprocess and connect over stdin/stdout.
    async with stdio_client(server_params) as (read, write):
        async with ClientSession(read, write) as session:
            await session.initialize()
            if "--demo" in sys.argv:
                await run_demo(session)
            else:
                await run_interactive(session)


if __name__ == "__main__":
    asyncio.run(main())
