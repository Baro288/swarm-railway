"""Deterministic scheduler/provider tests; no real Adaption requests are made."""
import asyncio
import json
import os
import threading
import unittest
from contextlib import ExitStack
from types import SimpleNamespace
from unittest.mock import patch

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
            {"task": "x" * 65537, "key_index": 1, "model": "qwen4-35b-a3b"},
            {"task": "x", "key_index": 0, "model": "qwen4-35b-a3b"},
            {"task": "x", "key_index": 1, "model": "not-allowed"},
            {"task": "x", "key_index": 1, "model": "qwen4-35b-a3b",
             "max_output_tokens": 25001},
        ):
            self.assertIn("error", await self.tools["run_single"](**kwargs))
        self.budgets[0].pause(20)
        blocked = await self.tools["run_single"](
            task="x", key_index=1, model="qwen4-35b-a3b")
        self.assertGreater(blocked["retry_after_s"], 0)
        self.assertNotIn("job_id", blocked)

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


if __name__ == "__main__":
    unittest.main()
