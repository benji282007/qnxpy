#!/usr/bin/env python3
"""mcp_session - a minimal MCP client for trying qnx_mcp.py by hand or in CI.

Starts the server (any command, e.g. over ssh), does the MCP handshake, then
reads tool calls from stdin, one per line, and prints a readable transcript:

    TOOL_NAME {"json": "arguments"}
    # a comment line is echoed as-is

    python3 mcp/mcp_session.py -- ssh -p 2222 root@localhost \\
        'cd /tmp/qnxpy && PYTHONPATH=. python3 qnx_mcp.py --allow-write --allow-exec' < calls.txt

SPDX-License-Identifier: Apache-2.0
"""
import json
import subprocess
import sys


def main():
    if "--" not in sys.argv:
        sys.exit(__doc__)
    cmd = sys.argv[sys.argv.index("--") + 1:]
    p = subprocess.Popen(cmd, stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True)
    n = 0

    def rpc(method, params):
        nonlocal n
        n += 1
        p.stdin.write(json.dumps({"jsonrpc": "2.0", "id": n, "method": method, "params": params}) + "\n")
        p.stdin.flush()
        line = p.stdout.readline()
        if not line:
            sys.exit("server exited")
        return json.loads(line)

    init = rpc("initialize", {"protocolVersion": "2025-06-18", "capabilities": {},
                              "clientInfo": {"name": "mcp_session", "version": "1"}})["result"]
    p.stdin.write('{"jsonrpc":"2.0","method":"notifications/initialized"}\n')
    tools = rpc("tools/list", {})["result"]["tools"]
    print("connected to %s %s, %d tools: %s\n" % (init["serverInfo"]["name"], init["serverInfo"]["version"],
                                                len(tools), ", ".join(t["name"] for t in tools)))
    for line in sys.stdin:
        line = line.rstrip("\n")
        if not line.strip():
            print()
            continue
        if line.startswith("#"):
            print(line)
            continue
        name, _, args = line.partition(" ")
        args = json.loads(args) if args.strip() else {}
        print(">>> %s %s" % (name, json.dumps(args)))
        r = rpc("tools/call", {"name": name, "arguments": args})
        if "error" in r:
            print("<<< protocol error: %s" % r["error"]["message"])
            continue
        res = r["result"]
        text = res["content"][0]["text"]
        if not res.get("isError"):
            try:                                   # compact JSON for the transcript
                text = json.dumps(json.loads(text), separators=(", ", ": "))
            except ValueError:
                pass
        print("<<< %s%s" % ("ERROR " if res.get("isError") else "", text))
    p.stdin.close()
    p.wait()


if __name__ == "__main__":
    main()
