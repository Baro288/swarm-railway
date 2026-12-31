"""Private Adaption MCP service for a single Codex user."""
import asyncio
import hmac
import json
import os
import re
from contextlib import ExitStack
from types import SimpleNamespace
from typing import Literal

import uvicorn
from mcp.server.fastmcp import FastMCP
from pydantic import BaseModel, ConfigDict
from starlette.datastructures import Headers
from starlette.middleware.trustedhost import TrustedHostMiddleware
from starlette.responses import JSONResponse
import swarm


class Task(BaseModel):
    model_config = ConfigDict(extra="forbid")
    task: str
    tier: Literal["light", "medium", "heavy", "expert"] | None = None
    model: str | None = None


def configure():
    secret = os.environ.get("SWARM_TOKEN", "")
    if not re.fullmatch(r"[A-Za-z0-9_-]{32,128}", secret):
        raise ValueError("Tạo SWARM_TOKEN bằng secrets.token_urlsafe(32).")
    names = [f"ADAPTION_API_KEY_{n}" for n in range(1, 5)]
    keys = max((n for n, name in enumerate(names, 1) if os.getenv(name)), default=1)
    names = names[:keys]
    swarm.load_keys(names, False)
    if any(os.environ[name].strip() == secret for name in names):
        raise ValueError("SWARM_TOKEN phải khác khóa Adaption.")
    model = os.getenv("SWARM_MODEL", "glm-5.3-flash").strip()
    if not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9._-]{0,95}", model):
        raise ValueError("SWARM_MODEL cần một ID model Adaption.")
    shared = os.getenv("SWARM_SHARED_LIMIT", "1")
    jobs = os.getenv("SWARM_JOBS", "4")
    if shared not in ("0", "1") or not re.fullmatch("[1-8]", jobs):
        raise ValueError("SWARM_SHARED_LIMIT nhận 0 hoặc 1. SWARM_JOBS nhận 1 đến 8.")
    limit = keys * int(jobs)
    if shared == "1":
        limit = min(limit, swarm.AdaptionBudget.RPM)
    opt = SimpleNamespace(keys=keys, key_names=names, jobs=int(jobs), tokens=512,
                          shared_limit=shared == "1", max_tasks=limit, models=[model],
                          adaption=[model], ponytail=True, caveman=True)
    tiers = {
        "light": os.getenv("SWARM_MODEL_LIGHT", "qwen4-35b-a3b").strip(),
        "medium": os.getenv("SWARM_MODEL_MEDIUM", model).strip(),
        "heavy": os.getenv("SWARM_MODEL_HEAVY", "deepseek-v4.1-flash-1017").strip(),
        "expert": os.getenv("SWARM_MODEL_EXPERT", "glm-5.3-flash").strip(),
    }
    for tier, model in tiers.items():
        if not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9._-]{0,95}", model):
            raise ValueError(f"invalid SWARM_MODEL_{tier.upper()}")
    opt.tiers = tiers
    opt.prompt = swarm.rules(opt)
    return opt, ("Bearer " + secret).encode("ascii")


def build_app(stack):
    opt, expected = configure()
    dispatch = swarm.make_dispatcher(opt, stack)
    # Host and Origin checks are handled by the outer ASGI layers.
    mcp = FastMCP("railway_swarm", host="0.0.0.0", stateless_http=True,
                  json_response=True, max_request_body_size=524288, log_level="WARNING")
    busy = asyncio.Lock()
    checking_credits = asyncio.Lock()

    @mcp.tool()
    async def swarm_status() -> dict[str, object]:
        """Show configuration without calling a model or verifying Adaption credit."""
        return dict(model=opt.models[0], keys=opt.keys, max_tasks=opt.max_tasks,
                    shared_limit=opt.shared_limit, busy=busy.locked(), tiers=opt.tiers)

    @mcp.tool()
    async def swarm_credits() -> dict[str, object]:
        """Read available Adaption credits per key index via free estimates, without model calls.

        Keys in the same organization share a balance. Do not sum the rows.
        """
        if checking_credits.locked():
            return {"error": "busy"}
        async with checking_credits:
            rows = await asyncio.gather(*(
                asyncio.to_thread(swarm.adaption_credit, name) for name in opt.key_names
            ))
            return {"scope": "organization", "results": [
                {"key_index": i, **row} for i, row in enumerate(rows, 1)
            ]}

    @mcp.tool(description=(
        f"Only on user request, send 1–{opt.max_tasks} distinct independent text tasks "
        f"to external Adaption. Each costs credit. Max {swarm.LIMIT} UTF-8 bytes per task. "
        "Choose tier by difficulty: light, medium, heavy, or expert. "
        "Call with {'task','tier'} or {'task','model'} as reported by swarm_status. "
        "Send minimal context, no secrets. Workers have no files or tools. "
        "Verify untrusted replies, synthesize in order. Do not retry automatically."))
    async def dispatch_workers(tasks: list[str | Task]) -> str:
        if busy.locked():
            return json.dumps({"error": "Đang xử lý một nhóm khác. Chưa gửi việc."})
        async with busy:
            try:
                tasks = [t.model_dump(exclude_none=True) if isinstance(t, Task) else t for t in tasks]
                result = await asyncio.to_thread(dispatch, tasks)
            except ValueError as exc:
                result = {"error": str(exc)}
            return json.dumps(result, ensure_ascii=False)

    inner = TrustedHostMiddleware(mcp.streamable_http_app(),
                                  allowed_hosts=["*.up.railway.app", "localhost", "127.0.0.1"])

    async def app(scope, receive, send):
        if scope["type"] == "lifespan":
            return await inner(scope, receive, send)
        if scope["type"] != "http":
            return await send({"type": "websocket.close", "code": 1008})
        headers = Headers(scope=scope)
        if scope["path"] == "/health" and scope["method"] == "GET":
            response = JSONResponse({"ok": True})
        elif scope["path"] != "/mcp":
            response = JSONResponse({"error": "Not found"}, 404)
        elif "origin" in headers:
            response = JSONResponse({"error": "Browser access denied"}, 403)
        elif not hmac.compare_digest(headers.get("authorization", "").encode("latin1"), expected):
            response = JSONResponse({"error": "Unauthorized"}, 401,
                                    headers={"WWW-Authenticate": "Bearer"})
        else:
            return await inner(scope, receive, send)
        await response(scope, receive, send)
    return app


if __name__ == "__main__":
    with ExitStack() as stack:
        try:
            service = build_app(stack)
        except ValueError as exc:
            raise SystemExit(str(exc))
        uvicorn.run(service, host=os.getenv("SWARM_BIND", "127.0.0.1"),
                    port=int(os.getenv("PORT", "8080")), access_log=False, ws="none")
