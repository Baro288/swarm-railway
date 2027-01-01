import os
import unittest
from contextlib import ExitStack
from unittest.mock import patch

import server
import swarm
from test_credits import ENV


class RoutingTests(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch.dict(os.environ, ENV, clear=True))
        self.opt, _ = server.configure()
        self.dispatch = swarm.make_dispatcher(
            self.opt, self.enterContext(ExitStack())
        )

    @patch.object(swarm, "request_worker",
                  side_effect=lambda t, m, o, k, b: {"limit": o.tokens})
    def test_mixed(self, worker):
        rows = self.dispatch([
            "a",
            {"task": "b", "model": self.opt.tiers["heavy"]},
            {"task": "c", "tier": "expert"},
        ])["results"]
        self.assertEqual([r["limit"] for r in rows], [512, 5120, 6656])
        self.assertEqual([r["key_index"] for r in rows], [1, 2, 3])
        self.assertEqual([r["model"] for r in rows],
                         [self.opt.models[0], self.opt.tiers["heavy"], self.opt.tiers["expert"]])

        self.assertEqual(swarm.resolve_task({"task": "t", "tier": "medium"}, self.opt, 0),
                         ("t", "glm-5.3-flash", 3072))
        self.assertEqual(swarm.resolve_task({"task": "t", "tier": "light"}, self.opt, 0),
                         ("t", "qwen4-35b-a3b", 1024))
        self.assertEqual(swarm.resolve_task({"task": "t", "tier": "expert"}, self.opt, 0),
                         ("t", "glm-5.3-flash", 6656))

    def test_bad(self):
        with patch.object(swarm, "request_worker") as worker:
            for bad in [{"task": "x", "tier": "medium"}, {"task": "z", "tier": "bad"},
                        {"task": "z", "model": "bad"}, "á" * 1301]:
                with self.assertRaises(ValueError):
                    self.dispatch(["x", bad])
            worker.assert_not_called()
