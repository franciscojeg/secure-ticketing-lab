"""Local stdio MCP server. Read-only inventory and queue status in this lab.
No purchase tool, payment, or administrator access exposed to the model.
"""
import os
from mcp.server.fastmcp import FastMCP
from common import api

server = FastMCP("SecureTicketsLab")
# Use a short-lived Cognito ID token created by the local operator.
# An agent is not given AWS credentials or privileged operator actions.
cfg = {"ApiUrl": os.environ["LAB_API_URL"].rstrip("/")}
token = os.environ["LAB_ID_TOKEN"]

def query(path):
    status, data = api(cfg, token, "GET", path)
    if status != 200:
        return {"status": status, "error": data.get("error", data.get("message", "Request failed"))}
    return data

@server.tool()
def list_seats() -> dict:
    """List fictional seats, prices in cents, and availability."""
    return query("/seats")

@server.tool()
def queue_status() -> dict:
    """Check the authenticated lab user's queue status (does not admit them)."""
    return query("/queue")

if __name__ == "__main__":
    server.run(transport="stdio")
