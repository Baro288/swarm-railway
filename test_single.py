"""Deterministic scheduler/provider tests; no real Adaption requests are made."""
import asyncio
import json
import os
import threading
import unittest
from contextlib import ExitStack
from types import SimpleNamespace
from unittest.mock import patch
from starlette.testclient import TestClient

import swarm
import server
from test_credits import ENV


class SingleSchedulerTests(unittest.TestCase):
    def test_queued_swarm_blocks_single_until_actual_completion(self):
        scheduler = swarm.KeyScheduler(1)
        self.assertEqual(scheduler.reserve_swarm(1), [0])
        self.assertFalse(scheduler.reserve_single(0))
        scheduler.release_swarm(0)

    def test_all_keys_reserved_does_not_schedule_swarm_work(self):
        scheduler = swarm.KeyScheduler(2)
        self.assertTrue(scheduler.reserve_single(0))
        self.assertTrue(scheduler.reserve_single(1))
        self.assertEqual(scheduler.reserve_swarm(3), [])
        self.assertEqual(scheduler.swarm_inflight, [0, 0])
        scheduler.release_single(0)
        scheduler.release_single(1)

    def test_dispatch_releases_key_after_provider_error(self):
        opt = SimpleNamespace(keys=1, jobs=1, key_names=["ADAPTION_API_KEY_1"],
                              adaption=["model"], shared_limit=True, max_tasks=1,
                              models=["model"], tiers={"light": "model"}, tokens=512,
                              prompt="")
        scheduler = swarm.KeyScheduler(1)
        with ExitStack() as stack:
            dispatch = swarm.make_dispatcher(opt, stack, scheduler)
            with patch.object(swarm, "request_worker", return_value={"error": "fake"}):
                result = dispatch(["hello"])
        self.assertEqual(result["results"][0]["error"], "fake")
        self.assertEqual(scheduler.swarm_inflight, [0])
        self.assertTrue(scheduler.reserve_single(0))
        self.assertEqual(scheduler.reserve_swarm(1), [])
        scheduler.release_single(0)
        self.assertEqual(scheduler.reserve_swarm(1), [0])
        scheduler.release_swarm(0)

    def test_racing_swarm_and_single_have_exactly_one_winner(self):
        scheduler = swarm.KeyScheduler(1)
        barrier = threading.Barrier(3)
        result = []

        def swarm_start():
            barrier.wait()
            result.append(bool(scheduler.reserve_swarm(1)))

        def single_start():
            barrier.wait()
            result.append(scheduler.reserve_single(0))

        workers = [threading.Thread(target=swarm_start), threading.Thread(target=single_start)]
        for worker in workers:
            worker.start()
        barrier.wait()
        for worker in workers:
            worker.join()
        self.assertEqual(sum(result), 1)
        if scheduler.swarm_inflight[0]:
            scheduler.release_swarm(0)
        if scheduler.single_reserved[0]:
            scheduler.release_single(0)

    @patch.dict(os.environ, {"ADAPTION_API_KEY_1": "fake",
                             "ADAPTION_API_KEY_2": "fake-2"}, clear=True)
    def test_429_uses_shared_budget_and_does_not_retry(self):
        budget = swarm.AdaptionBudget()
        opt = SimpleNamespace(prompt="", adaption=["model"], tokens=20,
                              context=4096, tiers={"light": "model"})
        with patch("http.client.HTTPSConnection") as https:
            conn = https.return_value
            response = conn.getresponse.return_value
            response.status = 429
            response.headers = {"Retry-After": "30"}
            result = swarm.request_worker("x", "model", opt,
                                          "ADAPTION_API_KEY_1", budget)
            self.assertEqual(result["retry_after_s"], 30)
            shared_result = swarm.request_worker("y", "model", opt,
                                                 "ADAPTION_API_KEY_2", budget)
            self.assertGreater(shared_result["retry_after_s"], 0)
            self.assertEqual(conn.request.call_count, 1)


class RegisteredToolTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.env_patch = patch.dict(os.environ, ENV, clear=True)
        self.env_patch.start()
        self.addCleanup(self.env_patch.stop)
        self.stack = ExitStack()
        self.addCleanup(self.stack.close)
        self.tools = {}
        self.budgets = [swarm.AdaptionBudget() for _ in range(4)]

        tools = self.tools

        class FakeFastMCP:
            def __init__(self, *args, **kwargs):
                pass

            def tool(self, *args, **kwargs):
                def register(fn):
                    tools[fn.__name__] = fn
                    return fn
                return register

            def streamable_http_app(self):
                async def app(scope, receive, send):
                    return None
                return app

        with patch.object(server, "FastMCP", FakeFastMCP), \
             patch.object(swarm, "AdaptionBudget", side_effect=self.budgets):
            self.app = server.build_app(self.stack)

    async def test_status_has_four_keys_and_zero_retry_defaults(self):
        status = await self.tools["swarm_status"]()
        self.assertEqual(len(status["key_states"]), 4)
        self.assertEqual([row["key_index"] for row in status["key_states"]], [1, 2, 3, 4])
        self.assertEqual([row["retry_after_s"] for row in status["key_states"]], [0] * 4)
        self.assertEqual(status["single_context_limit"], 256000)
        self.assertEqual(status["single_local_tpm"], 220000)
        self.assertIsNone(status["single_default_max_output_tokens"])
        self.assertEqual(status["single_default_budget_mode"], "auto")
        self.assertEqual(set(status["single_models"]), {
            "gemma-4-31b-it", "gemma-4-26b-a4b-it", "qwen4-35b-a3b",
            "deepseek-v4.1-flash-1017", "glm-5.3-flash", "qwen-SEA-LION-v5-397b-a17b-plus"})
        self.assertEqual(status["tiers"]["light"], "qwen4-35b-a3b")

    async def test_run_single_cancel_poll_and_dispatch_excludes_reserved_key(self):
        started, finish = threading.Event(), threading.Event()

        def fake_single(task, model, opt, key_name, budget, tokens, timeout=120):
            if timeout == 600:
                started.set()
                finish.wait(3)
                return {"answer": "single result", "tokens_out": tokens}
            return {"answer": task}

        with patch.object(swarm, "timed_worker", side_effect=fake_single):
            launched = await self.tools["run_single"](
                task="single prompt", key_index=1, model="qwen4-35b-a3b",
                max_output_tokens=123)
            self.assertIn("job_id", launched)
            self.assertTrue(await asyncio.to_thread(started.wait, 2))
            job_id = launched["job_id"]
            status = await self.tools["swarm_status"]()
            self.assertTrue(status["key_states"][0]["single_reserved"])

            cancelling = await self.tools["cancel_single"](job_id)
            self.assertEqual(cancelling["status"], "running")
            self.assertTrue(cancelling["cancel_requested"])
            self.assertTrue(status["key_states"][0]["single_reserved"])

            dispatched = json.loads(await self.tools["dispatch_workers"]([
                {"task": "one", "tier": "light"},
                {"task": "two", "tier": "medium"},
                {"task": "three", "tier": "heavy"},
            ]))
            self.assertEqual([row["key_index"] for row in dispatched["results"]], [2, 3, 4])
            self.assertEqual([row["answer"] for row in dispatched["results"]],
                             ["one", "two", "three"])

            pending = await self.tools["single_status"](job_id)
            self.assertEqual(pending["status"], "running")
            self.assertTrue(pending["cancel_requested"])
            self.assertNotIn("result", pending)
            status = await self.tools["swarm_status"]()
            self.assertTrue(status["key_states"][0]["single_reserved"])

            finish.set()
            for _ in range(100):
                final = await self.tools["single_status"](job_id)
                if final["status"] != "running":
                    break
                await asyncio.sleep(0.01)
            self.assertEqual(final["status"], "cancelled")
            self.assertEqual(final["result"]["answer"], "single result")
            self.assertFalse((await self.tools["swarm_status"]())["key_states"][0]
                             ["single_reserved"])

    async def test_validation_and_rate_limit_response(self):
        for kwargs in (
            {"task": "", "key_index": 1, "model": "qwen4-35b-a3b"},
            {"task": "x" * 220000, "key_index": 1, "model": "qwen4-35b-a3b"},
            {"task": "x", "key_index": 0, "model": "qwen4-35b-a3b"},
            {"task": "x", "key_index": 1, "model": "not-allowed"},
            {"task": "x", "key_index": 1, "model": "qwen4-35b-a3b",
             "max_output_tokens": 256001},
            {"task": "x", "key_index": 1, "model": "qwen4-35b-a3b", "max_output_tokens": 0},
            {"task": "x", "key_index": 1, "model": "qwen4-35b-a3b", "max_output_tokens": True},
            {"task": "x", "key_index": 1, "model": "qwen4-35b-a3b", "max_output_tokens": "25000"},
            {"task": "x", "key_index": 1, "model": "qwen4-35b-a3b", "max_output_tokens": 2.5},
            {"task": "x", "key_index": True, "model": "qwen4-35b-a3b"},
            {"task": "x", "key_index": 1, "model": "qwen3.5-397b"},
            {"task": "x", "key_index": 1, "model": "glm-5.2"},
            {"task": "x", "key_index": 1, "model": "nemotron-SEA-LION-v4.8-120b-a12b"},
        ):
            self.assertIn("error", await self.tools["run_single"](**kwargs))
        self.budgets[0].pause(20)
        blocked = await self.tools["run_single"](
            task="x", key_index=1, model="qwen4-35b-a3b")
        self.assertGreater(blocked["retry_after_s"], 0)
        self.assertNotIn("job_id", blocked)


    async def test_single_context_boundary_default_and_large_input(self):
        opt, _ = server.configure()
        prompt = "é" * 40000  # 80 KiB UTF-8, past the old hard cap
        available = swarm.single_output_available(prompt, opt.prompt, self.budgets[0].TPM)
        self.assertGreater(available, 25000)
        with patch.object(swarm, "timed_worker", return_value={"answer": "synthetic"}) as worker:
            rejected = await self.tools["run_single"](
                task=prompt, key_index=1, model="gemma-4-31b-it", max_output_tokens=available + 1)
            self.assertEqual(rejected["context_limit_tokens"], 256000)
            self.assertEqual(rejected["effective_limit_tokens"], 220000)
            self.assertEqual(rejected["max_output_tokens_available"], available)
            self.assertEqual(rejected["estimated_input_tokens_reserved"] + available, 220000)
            worker.assert_not_called()
            launched = await self.tools["run_single"](
                task=prompt, key_index=1, model="gemma-4-31b-it", max_output_tokens=available)
            self.assertIn("job_id", launched)
            for _ in range(100):
                if (await self.tools["single_status"](launched["job_id"]))["status"] != "running":
                    break
                await asyncio.sleep(0.01)
            self.assertEqual(worker.call_args.args[0], prompt)
            self.assertEqual(worker.call_args.args[5], available)
            self.assertTrue(worker.call_args.args[2].single_mode)
            launched = await self.tools["run_single"](
                task="short", key_index=2, model="qwen-SEA-LION-v5-397b-a17b-plus")
            self.assertIn("job_id", launched)
            for _ in range(100):
                if (await self.tools["single_status"](launched["job_id"]))["status"] != "running":
                    break
                await asyncio.sleep(0.01)
            expected = swarm.single_output_available("short", opt.prompt, self.budgets[1].TPM)
            self.assertEqual(worker.call_args.args[5], expected)
            self.assertEqual(launched["max_output_tokens"], expected)
            self.assertEqual(launched["budget_mode"], "auto")

    async def test_single_uses_lower_runtime_tpm_before_key_reservation(self):
        self.budgets[0].TPM = 4000
        with patch.object(swarm, "timed_worker") as worker:
            rejected = await self.tools["run_single"](
                task="short", key_index=1, model="glm-5.3-flash", max_output_tokens=5000)
            self.assertEqual(rejected["effective_limit_tokens"], 4000)
            self.assertLess(rejected["max_output_tokens_available"], 4000)
            worker.assert_not_called()
            self.assertFalse((await self.tools["swarm_status"]())["key_states"][0]["single_reserved"])

    async def test_retained_single_results_bounded_by_bytes(self):
        payload = {"answer": "x" * (3500 * 1024)}
        ids = []
        with patch.object(swarm, "timed_worker", return_value=payload):
            for index in range(5):
                job = await self.tools["run_single"](task="x", key_index=index % 4 + 1,
                                                    model="glm-5.3-flash", max_output_tokens=1)
                ids.append(job["job_id"])
                for _ in range(100):
                    status = await self.tools["single_status"](job["job_id"])
                    if status["status"] != "running":
                        break
                    await asyncio.sleep(0.01)
                self.assertEqual(status["status"], "completed")
        self.assertIn("error", await self.tools["single_status"](ids[0]))
        self.assertEqual((await self.tools["single_status"](ids[-1]))["status"], "completed")

    async def test_credit_tool_skips_reserved_key_and_single_waits_for_credit(self):
        self.tools_app = self.app
        started, finish = threading.Event(), threading.Event()

        def fake_credit(key_name):
            started.set()
            finish.wait(3)
            return {"available_credits": 10}

        with patch.object(swarm, "adaption_credit", side_effect=fake_credit):
            # A credit request holds its reservation until the actual worker thread exits.
            checking = asyncio.create_task(self.tools["swarm_credits"]())
            self.assertTrue(await asyncio.to_thread(started.wait, 2))
            blocked = await self.tools["run_single"](
                task="x", key_index=1, model="qwen4-35b-a3b")
            self.assertIn("reserved", blocked["error"])
            finish.set()
            report = await checking
            self.assertEqual(report["results"][0]["available_credits"], 10)

        # Single reservation makes the corresponding credit row busy without a call.
        single_started, single_finish = threading.Event(), threading.Event()

        def fake_single(*args, **kwargs):
            single_started.set()
            single_finish.wait(3)
            return {"answer": "done"}

        with patch.object(swarm, "timed_worker", side_effect=fake_single), \
             patch.object(swarm, "adaption_credit", return_value={"available_credits": 10}) as credit:
            job = await self.tools["run_single"](
                task="x", key_index=1, model="qwen4-35b-a3b")
            self.assertTrue(await asyncio.to_thread(single_started.wait, 2))
            credits = await self.tools["swarm_credits"]()
            self.assertEqual(credits["results"][0], {"key_index": 1, "error": "busy"})
            self.assertCountEqual([call.args[0] for call in credit.call_args_list],
                                  [f"ADAPTION_API_KEY_{i}" for i in (2, 3, 4)])
            single_finish.set()
            for _ in range(100):
                final = await self.tools["single_status"](job["job_id"])
                if final["status"] != "running":
                    break
                await asyncio.sleep(0.01)
            self.assertEqual(final["status"], "completed")

    @patch.dict(os.environ, {"ADAPTION_API_KEY_1": "fake"}, clear=True)
    def test_fake_success_uses_requested_output_cap_and_timeout(self):
        opt = SimpleNamespace(prompt="", adaption=["model"], tokens=17,
                              context=4096, tiers={"light": "model"})
        response_body = b'{"choices":[{"message":{"content":"ok"},"finish_reason":"stop"}]}'
        with patch("http.client.HTTPSConnection") as https:
            conn = https.return_value
            response = conn.getresponse.return_value
            response.status = 200
            response.read.return_value = response_body
            result = swarm.timed_worker("hello", "model", opt,
                                        "ADAPTION_API_KEY_1", swarm.AdaptionBudget(),
                                        17, timeout=600)
            self.assertEqual(result["answer"], "ok")
            https.assert_called_once_with("api.prod.adaptionlabs.ai", timeout=600)
            self.assertEqual(conn.request.call_count, 1)


class SingleContextProviderTests(unittest.TestCase):
    def test_context_vs_tpm_reserve(self):
        self.assertEqual(swarm.single_input_reserve("é", "sys"), 2 + 3 + 1024)
        self.assertEqual(swarm.single_output_available("é", "sys", 1_000_000), 256000 - 1029)
        self.assertEqual(swarm.single_output_available("é", "sys", 250000), 250000 - 1029)
        self.assertEqual(swarm.single_output_available("é", "sys", 220000), 220000 - 1029)
        self.assertEqual(swarm.single_output_available("é", "sys", 1000), 0)

    @patch.dict(os.environ, {"ADAPTION_API_KEY_1": "fake"}, clear=True)
    def test_provider_exact_requested_budget_and_truncation(self):
        budget = swarm.AdaptionBudget()
        task, prompt = "hello", "system"
        tokens = swarm.single_output_available(task, prompt, budget.TPM)
        opt = SimpleNamespace(prompt=prompt, adaption=["model"], tokens=tokens, single_mode=True)
        with patch.object(budget, "reserve_single", wraps=budget.reserve_single) as reserve,              patch("http.client.HTTPSConnection") as https:
            response = https.return_value.getresponse.return_value
            response.status = 200
            response.read.return_value = json.dumps({
                "choices": [{"message": {"content": "x" * 1_100_000}, "finish_reason": "length"}],
                "usage": {"prompt_tokens": 9, "completion_tokens": tokens}}).encode()
            result = swarm.request_worker(task, "model", opt, "ADAPTION_API_KEY_1", budget, timeout=600)
            self.assertEqual(reserve.call_args.args[:2], (swarm.single_input_reserve(task, prompt), tokens))
            self.assertEqual(sum(n for _, n in budget.recent), 220000)
            self.assertEqual(budget.active, {})
            request = https.return_value.request.call_args
            self.assertEqual(request.args[0:2], ("POST", "/api/v1/chat/completions"))
            body = json.loads(request.args[2])
            self.assertEqual(body["max_completion_tokens"], tokens)
            self.assertNotIn("max_tokens", body)
            self.assertEqual(len(result["answer"]), 1_100_000)
            self.assertTrue(result["truncated"])
            self.assertEqual(result["tokens_out"], tokens)
            response.read.assert_called_once_with(swarm.SINGLE_RESPONSE_LIMIT + 1)
            https.assert_called_once_with("api.prod.adaptionlabs.ai", timeout=600)

    @patch.dict(os.environ, {"ADAPTION_API_KEY_1": "fake"}, clear=True)
    def test_direct_oversize_and_response_bound_fail_closed(self):
        budget = swarm.AdaptionBudget()
        opt = SimpleNamespace(prompt="", adaption=["model"], tokens=256000, single_mode=True)
        with patch("http.client.HTTPSConnection") as https:
            self.assertIn("error", swarm.request_worker("x", "model", opt, "ADAPTION_API_KEY_1", budget))
            https.assert_not_called()
            opt.tokens = 1
            reply = https.return_value.getresponse.return_value
            reply.status = 200
            reply.read.return_value = b"x" * (swarm.SINGLE_RESPONSE_LIMIT + 1)
            result = swarm.request_worker("x", "model", opt, "ADAPTION_API_KEY_1", budget)
            self.assertIn("4 MiB", result["error"])
            https.return_value.request.assert_called_once()

    @patch.dict(os.environ, {"ADAPTION_API_KEY_1": "fake", "ADAPTION_API_KEY_2": "fake2"}, clear=True)
    def test_single_429_shares_budget_without_retry(self):
        shared = swarm.AdaptionBudget()
        opt = SimpleNamespace(prompt="", adaption=["model"], tokens=100000, single_mode=True)
        with patch("http.client.HTTPSConnection") as https:
            reply = https.return_value.getresponse.return_value
            reply.status = 429
            reply.headers = {"Retry-After": "30"}
            result = swarm.request_worker("first", "model", opt, "ADAPTION_API_KEY_1", shared)
            self.assertEqual(result["retry_after_s"], 30)
            result = swarm.request_worker("second", "model", opt, "ADAPTION_API_KEY_2", shared)
            self.assertGreater(result["retry_after_s"], 0)
            self.assertEqual(https.return_value.request.call_count, 1)


class AutoReservationTests(unittest.TestCase):
    def test_auto_uses_remaining_budget_and_manual_default_is_not_implied(self):
        with patch("swarm.time.monotonic", return_value=1000), patch("swarm.time.sleep") as sleep:
            budget = swarm.AdaptionBudget()
            first = budget.reserve_single(1000, 25000, "manual")
            self.assertEqual(first, {"max_output_tokens": 25000})
            second = budget.reserve_single(2000, None, "auto")
            self.assertEqual(second, {"max_output_tokens": 192000})
            self.assertEqual(budget._used(1000), 220000)
            denied = budget.reserve_single(1, None, "zero")
            self.assertEqual(denied["max_output_tokens_available"], 0)
            self.assertGreater(denied["retry_after_s"], 0)
            self.assertNotIn("zero", budget.active)
            sleep.assert_not_called()

    def test_active_long_call_does_not_fall_out_of_rolling_window(self):
        clock = [1000]
        with patch("swarm.time.monotonic", side_effect=lambda: clock[0]):
            budget = swarm.AdaptionBudget()
            self.assertEqual(budget.reserve(60000, hold_id="swarm"), 0)
            clock[0] += 61
            booked = budget.reserve_single(1000, None, "single")
            self.assertEqual(booked, {"max_output_tokens": 159000})
            self.assertEqual(budget._used(clock[0]), 220000)
            budget.release("swarm")
            budget.release("single")
            self.assertEqual(budget._used(clock[0]), 220000)
            self.assertFalse(budget.active)
            clock[0] += 61
            self.assertEqual(budget.reserve_single(1000, None, "fresh"), {"max_output_tokens": 219000})

    def test_two_auto_reservations_cannot_both_drain_shared_budget(self):
        with patch("swarm.time.monotonic", return_value=1000), patch("swarm.time.sleep") as sleep:
            budget = swarm.AdaptionBudget()
            gate = threading.Barrier(2)
            outcomes = []
            def submit(key):
                gate.wait()
                outcomes.append(budget.reserve_single(1000, None, key))
            threads = [threading.Thread(target=submit, args=(key,)) for key in ("a", "b")]
            for worker in threads: worker.start()
            for worker in threads: worker.join()
            self.assertEqual(sum("max_output_tokens" in item for item in outcomes), 1)
            self.assertEqual(sum("error" in item for item in outcomes), 1)
            self.assertEqual(budget._used(1000), 220000)
            sleep.assert_not_called()

    def test_auto_respects_rate_slot_and_impossible_input(self):
        with patch("swarm.time.monotonic", return_value=1000), patch("swarm.time.sleep") as sleep:
            budget = swarm.AdaptionBudget()
            for index in range(budget.BURST):
                self.assertEqual(budget.reserve_single(1000, 1, str(index)), {"max_output_tokens": 1})
            gated = budget.reserve_single(1000, None, "rate")
            self.assertGreater(gated["retry_after_s"], 0)
            self.assertNotIn("rate", budget.active)
            impossible = budget.reserve_single(220000, None, "too-long")
            self.assertEqual(impossible["max_output_tokens_available"], 0)
            self.assertNotIn("retry_after_s", impossible)
            sleep.assert_not_called()

    @patch.dict(os.environ, {"ADAPTION_API_KEY_1": "fake"}, clear=True)
    def test_prebooked_worker_never_double_reserves_and_late_429_blocks(self):
        budget = swarm.AdaptionBudget()
        task, prompt = "x", "sys"
        reserved = swarm.single_input_reserve(task, prompt)
        first = budget.reserve_single(reserved, 5000, "one")
        opt = SimpleNamespace(prompt=prompt, adaption=["model"], tokens=first["max_output_tokens"],
                              single_mode=True, single_reservation_id="one")
        with patch("http.client.HTTPSConnection") as https:
            response = https.return_value.getresponse.return_value
            response.status = 200
            response.read.return_value = b'{"choices":[{"message":{"content":"ok"},"finish_reason":"stop"}]}'
            self.assertEqual(swarm.request_worker(task, "model", opt, "ADAPTION_API_KEY_1", budget)["answer"], "ok")
            self.assertEqual(sum(n for _, n in budget.recent), reserved + 5000)
            self.assertNotIn("one", budget.active)
            self.assertEqual(https.return_value.request.call_count, 1)
            budget.reserve_single(reserved, 5000, "two")
            budget.pause(30)
            opt.single_reservation_id = "two"
            result = swarm.request_worker(task, "model", opt, "ADAPTION_API_KEY_1", budget)
            self.assertGreater(result["retry_after_s"], 0)
            self.assertEqual(https.return_value.request.call_count, 1)
            self.assertNotIn("two", budget.active)



class ActualSingleMcpSchemaTests(unittest.TestCase):
    @patch.dict(os.environ, ENV, clear=True)
    def test_real_mcp_schema_and_tool_call(self):
        with ExitStack() as stack:
            client = stack.enter_context(TestClient(server.build_app(stack), base_url="http://localhost"))
            headers = {"Authorization": "Bearer " + ENV["SWARM_TOKEN"],
                       "Accept": "application/json, text/event-stream"}
            def rpc(method, params=None):
                req = {"jsonrpc": "2.0", "id": 1, "method": method}
                if params is not None:
                    req["params"] = params
                response = client.post("/mcp", headers=headers, json=req)
                self.assertEqual(response.status_code, 200)
                return response.json()
            schema = next(t["inputSchema"] for t in rpc("tools/list")["result"]["tools"] if t["name"]=="run_single")
            props = schema["properties"]
            self.assertEqual(props["task"]["maxLength"], 256000)
            cap = next(v for v in props["max_output_tokens"]["anyOf"] if v.get("type") == "integer")
            self.assertEqual(cap["maximum"], 256000)
            self.assertEqual(cap["minimum"], 1)
            self.assertIsNone(props["max_output_tokens"]["default"])
            self.assertNotIn("max_output_tokens", schema["required"])
            self.assertCountEqual(props["model"]["enum"], server.SINGLE_MODELS)
            with patch.object(swarm, "timed_worker", return_value={"answer": "mock"}) as worker:
                result = rpc("tools/call", {"name": "run_single", "arguments": {
                    "task": "x", "key_index": 1, "model": "glm-5.3-flash", "max_output_tokens": 256000}})
                content = result["result"]
                self.assertIn("max_output_tokens_available", json.dumps(content))
                worker.assert_not_called()
                result = rpc("tools/call", {"name": "run_single", "arguments": {
                    "task": "x", "key_index": 1, "model": "glm-5.3-flash", "max_output_tokens": 100000}})
                self.assertIn("job_id", json.dumps(result["result"]))
                result = rpc("tools/call", {"name": "run_single", "arguments": {
                    "task": "x", "key_index": 2, "model": "glm-5.3-flash"}})
                self.assertIn("auto", json.dumps(result["result"]))
                self.assertIn("max_output_tokens", json.dumps(result["result"]))



if __name__ == "__main__":
    unittest.main()
