"""Private Adaption MCP service for a single Codex user."""
import asyncio
import hmac
import json
import math
import os
import re
import secrets
import threading
import time
from concurrent.futures import ThreadPoolExecutor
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


class SingleTask(BaseModel):
    model_config = ConfigDict(extra="forbid")
    task: str
    key_index: int
    model: str
    max_output_tokens: int = 25000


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
    scheduler = swarm.KeyScheduler(opt.keys)
    budgets = [swarm.AdaptionBudget() for _ in opt.key_names]
    if opt.shared_limit:
        budgets = [budgets[0]] * len(opt.key_names)
    dispatch = swarm.make_dispatcher(opt, stack, scheduler, budgets)
    # Host and Origin checks are handled by the outer ASGI layers.
    mcp = FastMCP("railway_swarm", host="0.0.0.0", stateless_http=True,
                  json_response=True, max_request_body_size=524288, log_level="WARNING")
    busy = asyncio.Lock()
    checking_credits = asyncio.Lock()
    single_pool = stack.enter_context(ThreadPoolExecutor(max_workers=opt.keys))
    jobs_lock = threading.Lock()
    jobs = {}
    job_order = []
    max_retained_jobs = 100

    credit_pool = stack.enter_context(ThreadPoolExecutor(max_workers=opt.keys))

    def finish_job(job_id, key_i, future):
        try:
            result = future.result()
            status = "failed" if result.get("error") else "completed"
            safe_result = result
        except Exception:
            status, safe_result = "failed", {"error": "Single request failed."}
        scheduler.release_single(key_i)
        with jobs_lock:
            job = jobs.get(job_id)
            if job:
                job["status"] = "cancelled" if job.get("cancel_requested") else status
                job["result"] = safe_result

    def run_single_job(request):
        prompt = request.task
        if not isinstance(prompt, str) or not prompt.strip():
            return {"error": "task must be nonempty."}
        try:
            prompt_bytes = prompt.encode("utf-8")
        except UnicodeEncodeError:
            return {"error": "task must be valid UTF-8."}
        if len(prompt_bytes) > 65536:
            return {"error": "task exceeds 65536 UTF-8 bytes."}
        if type(request.key_index) is not int or not 1 <= request.key_index <= opt.keys:
            return {"error": "key_index must identify a configured key."}
        if request.model not in set(opt.tiers.values()):
            return {"error": "model is not in the configured tier allowlist."}
        if type(request.max_output_tokens) is not int or not 1 <= request.max_output_tokens <= 25000:
            return {"error": "max_output_tokens must be between 1 and 25000."}
        key_i = request.key_index - 1
        with budgets[key_i].lock:
            wait = max(0, math.ceil(budgets[key_i].blocked_until - time.monotonic()))
        if wait:
            return {"error": "Selected key is blocked by the Adaption rate limit.",
                    "retry_after_s": wait}
        if not scheduler.reserve_single(key_i):
            return {"error": "Selected key has queued or running swarm work or is reserved."}
        job_id = secrets.token_urlsafe(18)
        try:
            with jobs_lock:
                while len(jobs) >= max_retained_jobs:
                    stale = next((old for old in job_order
                                  if old in jobs and jobs[old]["status"] != "running"), None)
                    if stale is None:
                        scheduler.release_single(key_i)
                        return {"error": "Single job capacity is full."}
                    jobs.pop(stale, None)
                    job_order.remove(stale)
                jobs[job_id] = {"status": "running", "result": None,
                                "cancel_requested": False}
                job_order.append(job_id)
            future = single_pool.submit(swarm.timed_worker, prompt, request.model, opt,
                                        opt.key_names[key_i], budgets[key_i],
                                        request.max_output_tokens, 600)
            future.add_done_callback(lambda done, jid=job_id, i=key_i: finish_job(jid, i, done))
        except Exception:
            with jobs_lock:
                jobs.pop(job_id, None)
                if job_id in job_order:
                    job_order.remove(job_id)
            scheduler.release_single(key_i)
            return {"error": "Could not start single request."}
        return {"job_id": job_id, "status": "running"}

    @mcp.tool()
    async def swarm_status() -> dict[str, object]:
        """Show configuration without calling a model or verifying Adaption credit."""
        return dict(model=opt.models[0], keys=opt.keys, max_tasks=opt.max_tasks,
                    shared_limit=opt.shared_limit, busy=busy.locked(), tiers=opt.tiers,
                    key_states=scheduler.snapshot(budgets))

    @mcp.tool()
    async def run_single(task: str, key_index: int, model: str,
                         max_output_tokens: int = 25000) -> dict[str, object]:
        """Only on user request, send one task to Adaption; it costs credit and must contain no secrets."""
        try:
            request = SingleTask(task=task, key_index=key_index, model=model,
                                 max_output_tokens=max_output_tokens)
        except Exception:
            return {"error": "Invalid single request."}
        return await asyncio.to_thread(run_single_job, request)

    @mcp.tool()
    async def single_status(job_id: str) -> dict[str, object]:
        """Read status and result for an in-memory single request."""
        with jobs_lock:
            job = jobs.get(job_id)
            if not job:
                return {"error": "Unknown or expired job_id."}
            response = {"job_id": job_id, "status": job["status"]}
            if job["status"] != "running":
                response["result"] = job["result"]
            elif job["cancel_requested"]:
                response["cancel_requested"] = True
            return response

    @mcp.tool()
    async def cancel_single(job_id: str) -> dict[str, object]:
        """Mark a running request for cancellation; local completion releases its key."""
        with jobs_lock:
            job = jobs.get(job_id)
            if not job:
                return {"error": "Unknown or expired job_id."}
            if job["status"] != "running":
                return {"job_id": job_id, "status": job["status"]}
            job["cancel_requested"] = True
            return {"job_id": job_id, "status": "running",
                    "cancel_requested": True}

    @mcp.tool()
    async def swarm_credits() -> dict[str, object]:
        """Read available Adaption credits per key index via free estimates, without model calls.

        Keys in the same organization share a balance. Do not sum the rows.
        """
        if checking_credits.locked():
            return {"error": "busy"}
        async with checking_credits:
            rows = []
            futures = []
            for i, name in enumerate(opt.key_names):
                if not scheduler.reserve_credit(i):
                    rows.append((i, None))
                    continue
                try:
                    future = credit_pool.submit(swarm.adaption_credit, name)
                except Exception:
                    scheduler.release_credit(i)
                    rows.append((i, None))
                    continue
                future.add_done_callback(lambda _future, key=i: scheduler.release_credit(key))
                rows.append((i, future))
                futures.append(future)
            if futures:
                await asyncio.gather(*(asyncio.wrap_future(future) for future in futures),
                                     return_exceptions=True)
            report = []
            for i, future in rows:
                if future is None:
                    report.append({"key_index": i + 1, "error": "busy"})
                    continue
                try:
                    report.append({"key_index": i + 1, **future.result()})
                except Exception:
                    report.append({"key_index": i + 1, "error": "connection_error"})
            return {"scope": "organization", "results": report}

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
