"""Local MCP Apps host for the review demo."""

from pathlib import Path

from mcp import Client
from mcp.client.extension import advertise
from mcp.server.apps import APP_MIME_TYPE, EXTENSION_ID
from starlette.applications import Starlette
from starlette.responses import HTMLResponse, JSONResponse
from starlette.routing import Route

from .server import URI, build_server

SERVER = build_server()
APPS = advertise(EXTENSION_ID, {"mimeTypes": [APP_MIME_TYPE]})


async def home(request):
    return HTMLResponse(Path(__file__).with_name("host.html").read_text(encoding="utf-8"))


async def resource(request):
    async with Client(SERVER, extensions=[APPS]) as client:
        result = await client.read_resource(URI)
    return HTMLResponse(result.contents[0].text)


async def call(request):
    if request.headers.get("content-type") != "application/json":
        return JSONResponse({"error": "JSON required"}, status_code=415)
    try:
        body = await request.json()
        if not isinstance(body, dict) or body.get("name") not in (
            "list_cases",
            "review_case",
            "flag_case",
        ):
            return JSONResponse({"error": "Unsupported operation"}, status_code=400)
        args = body.get("arguments", {})
        if not isinstance(args, dict):
            return JSONResponse({"error": "Invalid arguments"}, status_code=400)
        async with Client(SERVER, extensions=[APPS]) as client:
            result = await client.call_tool(body["name"], args)
        return JSONResponse(result.model_dump(mode="json", by_alias=True, exclude_none=True))
    except (ValueError, TypeError):
        return JSONResponse({"error": "Invalid request"}, status_code=400)


app = Starlette(
    routes=[
        Route("/", home),
        Route("/view", resource),
        Route("/tool", call, methods=["POST"]),
    ]
)
