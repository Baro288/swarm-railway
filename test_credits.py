"""Run with python -m unittest. All connections use fake keys and local doubles."""
from contextlib import ExitStack, redirect_stdout
import io
import json
import os
from pathlib import Path
import runpy
import unittest
from unittest.mock import patch, MagicMock

from starlette.testclient import TestClient

import server
import swarm


cli = runpy.run_path(str(Path(__file__).with_name("swarm-credits")))
KEYS = {f"ADAPTION_API_KEY_{i}": f"fake-key-{i}" for i in range(1, 5)}
ENV = dict(KEYS, SWARM_TOKEN="x" * 40, SWARM_SHARED_LIMIT="0", SWARM_JOBS="8")


class CreditTests(unittest.TestCase):
    @patch.dict(os.environ, ENV, clear=True)
    def query(self, payload, status=200):
        with patch("http.client.HTTPSConnection") as https:
            conn = https.return_value
            reply = conn.getresponse.return_value
            reply.status = status
            reply.read.return_value = payload
            result = swarm.adaption_credit("ADAPTION_API_KEY_2")
            https.assert_called_once_with("api.prod.adaptionlabs.ai", timeout=12)
            conn.request.assert_called_once()
            method, path, body, headers = conn.request.call_args.args
            self.assertEqual((method, path), ("POST", "/api/v1/datasets/invent"))
            self.assertIs(json.loads(body)["estimate"], True)
            self.assertEqual(headers["Authorization"], "Bearer fake-key-2")
            conn.close.assert_called_once()
            return result

    def test_reports_available_only(self):
        for amount in (0, 1999.999944):
            raw = json.dumps(dict(estimate=True, id=None, estimated_credits=45,
                                  available_credits=amount, name="private"))
            self.assertEqual(self.query(raw), {"available_credits": amount})

    def test_rejects_invalid_or_unconfirmed_balance(self):
        for raw in ("oops", "[]", '{"estimate":true,"estimated_credits":7}',
                    '{"estimate":false,"available_credits":4}',
                    '{"estimate":true,"id":"created","available_credits":4}',
                    '{"estimate":true,"available_credits":true}',
                    '{"estimate":true,"available_credits":NaN}'):
            self.assertEqual(self.query(raw), {"error": "invalid_estimate"})
        for status in (302, 401, 403, 429, 500):
            self.assertEqual(self.query("private", status), {"error": f"HTTP {status}"})

    @patch.dict(os.environ, ENV, clear=True)
    def test_connection_error(self):
        with patch("http.client.HTTPSConnection") as https:
            https.return_value.getresponse.side_effect = TimeoutError("private")
            self.assertEqual(swarm.adaption_credit("ADAPTION_API_KEY_1"),
                             {"error": "connection_error"})

    @patch.dict(os.environ, ENV, clear=True)
    def test_cli_to_mcp(self):
        with ExitStack() as stack:
            client = stack.enter_context(TestClient(server.build_app(stack), base_url="http://localhost"))
            self.assertEqual(client.post("/mcp").status_code, 401)
            self.assertEqual(client.post("/mcp", headers={"origin": "http://localhost"}).status_code, 403)
            self.assertEqual(client.get("/health").json(), {"ok": True})

            def respond(method, path, body, headers):
                result = client.request(method, path, content=body, headers=headers)
                response.status = result.status_code
                response.read.return_value = result.content

            response = MagicMock()
            conn = stack.enter_context(patch("http.client.HTTPSConnection")).return_value
            conn.request.side_effect = respond
            conn.getresponse.return_value = response
            def lookup(name):
                index = int(name[-1])
                if index == 2:
                    return {"error": "HTTP 403"}
                return {"available_credits": index - 1}

            check = stack.enter_context(patch.object(swarm, "adaption_credit", side_effect=lookup))
            worker = stack.enter_context(patch.object(swarm, "request_worker"))
            report = cli["credits"]("localhost", ENV["SWARM_TOKEN"])
            self.assertCountEqual([call.args[0] for call in check.call_args_list], KEYS)
            self.assertEqual([r["key_index"] for r in report["results"]], [1, 2, 3, 4])
            self.assertEqual(report["scope"], "organization")
            out = io.StringIO()
            with redirect_stdout(out):
                self.assertEqual(cli["display"](report), 1)
            self.assertEqual([line.split() for line in out.getvalue().splitlines()[1:]],
                             [["Key", "1", "0"], ["Key", "2", "HTTP", "403"],
                              ["Key", "3", "2"], ["Key", "4", "3"]])
            worker.assert_not_called()


if __name__ == "__main__":
    unittest.main()
