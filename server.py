import os
import shutil
from pathlib import Path
from mcp.server.mcpserver import MCPServer
from mcp.server.mcpserver.exceptions import ToolError

# Create the MCP server instance (in mcp 2.x, FastMCP was renamed to MCPServer).
mcp = MCPServer("AI File Assistant")

# Restrict every file operation to the sandboxed workspace folder.
# On Vercel serverless, the deployment bundle is read-only, so seed a writable /tmp workspace.
SEED_WORKSPACE_DIR = (Path(__file__).parent / "workspace").resolve()
IS_SERVERLESS = bool(os.getenv("VERCEL"))
if IS_SERVERLESS:
    WORKSPACE_DIR = Path(os.getenv("MCP_WORKSPACE_DIR", "/tmp/mcp_workspace")).resolve()
    if not WORKSPACE_DIR.exists():
        WORKSPACE_DIR.mkdir(parents=True, exist_ok=True)
        if SEED_WORKSPACE_DIR.exists():
            shutil.copytree(SEED_WORKSPACE_DIR, WORKSPACE_DIR, dirs_exist_ok=True)
else:
    WORKSPACE_DIR = Path(os.getenv("MCP_WORKSPACE_DIR", str(SEED_WORKSPACE_DIR))).resolve()
    WORKSPACE_DIR.mkdir(parents=True, exist_ok=True)

MAX_READ_BYTES = 2 * 1024 * 1024  # 2 MB safety limit for text reads


def _resolve_safe_path(relative_path: str) -> Path:
    """Resolve a relative path and ensure it stays inside WORKSPACE_DIR."""
    if "\x00" in relative_path:
        raise ToolError("Invalid path: null byte not allowed.")

    target = (WORKSPACE_DIR / relative_path).resolve()
    if not target.is_relative_to(WORKSPACE_DIR):
        raise ToolError("Access denied: path must stay inside the workspace folder.")

    return target


def _format_rel(path: Path) -> str:
    """Format a workspace path using forward slashes."""
    return path.relative_to(WORKSPACE_DIR).as_posix()


@mcp.tool()
def list_files(subfolder: str = "") -> list[str]:
    """List files and folders inside the workspace directory.

    Args:
        subfolder: Optional relative folder path inside workspace (default: root).
    """
    target_dir = _resolve_safe_path(subfolder)

    if not target_dir.exists() or not target_dir.is_dir():
        raise ToolError(f"Folder not found: '{subfolder}'")

    entries: list[str] = []
    for item in sorted(target_dir.iterdir(), key=lambda p: p.name.lower()):
        rel_path = _format_rel(item)
        entries.append(f"{rel_path}/" if item.is_dir() else rel_path)

    return entries


@mcp.tool()
def read_file(path: str) -> str:
    """Read and return the contents of a UTF-8 text file in the workspace.

    Args:
        path: Relative path to the file inside workspace (e.g., 'notes.md').
    """
    target = _resolve_safe_path(path)

    if not target.exists():
        raise ToolError(f"File not found: '{path}'")
    if target.is_dir():
        raise ToolError(f"'{path}' is a folder, not a file.")

    size = target.stat().st_size
    if size > MAX_READ_BYTES:
        raise ToolError(
            f"File '{path}' is too large to read ({size} bytes; limit is {MAX_READ_BYTES})."
        )

    try:
        return target.read_text(encoding="utf-8")
    except UnicodeDecodeError as exc:
        raise ToolError(f"File '{path}' is not a readable UTF-8 text file.") from exc


@mcp.tool()
def write_file(path: str, content: str) -> str:
    """Create or overwrite a UTF-8 text file inside the workspace.

    Parent folders are created automatically if they do not exist.

    Args:
        path: Relative path to the file inside workspace (e.g., 'todo.txt').
        content: Full text content to write to the file.
    """
    target = _resolve_safe_path(path)
    if target == WORKSPACE_DIR:
        raise ToolError("Please provide a file path, not the workspace root.")
    if target.exists() and target.is_dir():
        raise ToolError(f"Cannot overwrite folder '{path}' with a file.")

    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(content, encoding="utf-8")
    return f"Successfully wrote {len(content)} characters to '{_format_rel(target)}'."


@mcp.tool()
def append_file(path: str, content: str) -> str:
    """Append text to the end of a file in the workspace (creates it if missing).

    Args:
        path: Relative path to the file inside workspace.
        content: Text content to append.
    """
    target = _resolve_safe_path(path)
    if target == WORKSPACE_DIR:
        raise ToolError("Please provide a file path, not the workspace root.")
    if target.exists() and target.is_dir():
        raise ToolError(f"Cannot append to folder '{path}'.")

    target.parent.mkdir(parents=True, exist_ok=True)
    with target.open("a", encoding="utf-8") as handle:
        handle.write(content)

    return f"Successfully appended {len(content)} characters to '{_format_rel(target)}'."


@mcp.tool()
def delete_file(path: str) -> str:
    """Delete a file inside the workspace (folders are not deleted).

    Args:
        path: Relative path to the file to delete inside workspace.
    """
    target = _resolve_safe_path(path)
    if target == WORKSPACE_DIR:
        raise ToolError("Cannot delete the workspace root folder.")
    if not target.exists():
        raise ToolError(f"File not found: '{path}'")
    if target.is_dir():
        raise ToolError(f"Refusing to delete folder '{path}'; only files are supported.")

    target.unlink()
    return f"Successfully deleted '{_format_rel(target)}'."


@mcp.tool()
def create_folder(path: str) -> str:
    """Create a folder (including any missing parent folders) inside the workspace.

    Args:
        path: Relative folder path to create inside workspace.
    """
    target = _resolve_safe_path(path)
    if target == WORKSPACE_DIR:
        return "Workspace root folder already exists."
    if target.exists() and target.is_file():
        raise ToolError(f"A file already exists at '{path}'.")

    target.mkdir(parents=True, exist_ok=True)
    return f"Folder ready: '{_format_rel(target)}/'."


@mcp.tool()
def search_files(query: str, subfolder: str = "") -> list[str]:
    """Search filenames and UTF-8 text file contents for a query (case-insensitive).

    Args:
        query: Text to search for.
        subfolder: Optional relative folder path to limit the search.
    """
    if not query.strip():
        raise ToolError("Search query cannot be empty.")

    root = _resolve_safe_path(subfolder)
    if not root.exists() or not root.is_dir():
        raise ToolError(f"Folder not found: '{subfolder}'")

    needle = query.lower()
    matches: list[str] = []

    for item in sorted(root.rglob("*"), key=lambda p: p.as_posix().lower()):
        if not item.is_file():
            continue

        rel_path = _format_rel(item)
        if needle in rel_path.lower():
            matches.append(f"{rel_path} (filename match)")
            continue

        if item.stat().st_size <= MAX_READ_BYTES:
            try:
                content = item.read_text(encoding="utf-8")
            except UnicodeDecodeError:
                continue

            for line_no, line in enumerate(content.splitlines(), start=1):
                if needle in line.lower():
                    snippet = line.strip()[:100]
                    matches.append(f"{rel_path}:{line_no}: {snippet}")
                    break

    return matches


if __name__ == "__main__":
    # Run the server over stdio (standard input/output), used by local MCP clients.
    mcp.run(transport="stdio")
