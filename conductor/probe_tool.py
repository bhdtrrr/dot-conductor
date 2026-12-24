"""Single-purpose stdio MCP tool for desktop self-tests, with no optional dependencies."""
import json
from pathlib import Path
import sys


TOOL = {
    "name": "read_challenge",
    "description": "Read the verification code from the temporary test file.",
    "inputSchema": {"type": "object", "properties": {}, "additionalProperties": False},
    "annotations": {"readOnlyHint": True, "openWorldHint": False},
}


def serve(directory):
    # The parent provides the directory. There is no model-controlled path or command.
    path = directory / "challenge.txt"
    for line in sys.stdin.buffer:
        request = json.loads(line)
        if "id" not in request:
            continue
        reply = {"jsonrpc": "2.0", "id": request["id"]}
        method = request.get("method")
        params = request.get("params") or {}
        if method == "initialize":
            reply["result"] = {"protocolVersion": "2025-06-18", "capabilities": {"tools": {}},
                               "serverInfo": {"name": "probe", "version": "1.0"}}
        elif method == "ping":
            reply["result"] = {}
        elif method == "tools/list":
            reply["result"] = {"tools": [TOOL]}
        elif method == "tools/call" and params.get("name") == TOOL["name"] and not params.get("arguments"):
            reply["result"] = {"content": [{"type": "text", "text": path.read_text(encoding="ascii")}]}
        else:
            reply["error"] = {"code": -32601, "message": "Unsupported request"}
        print(json.dumps(reply), flush=True)


if __name__ == "__main__":
    serve(Path(sys.argv[1]))
