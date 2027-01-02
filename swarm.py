#!/usr/bin/env python3
"""Swarm cho Python 3.10+. Mặc định chạy Qwen trên Ollama.

  ollama pull qwen3:4b
  python swarm.py --jobs 2 "Viết hàm gộp CSV" "Nêu 3 ca kiểm thử gộp CSV"
  python swarm.py --model deepseek-r1:1.5b "Nêu lỗi thường gặp khi đọc CSV"

Ponytail ưu tiên code gọn, Caveman rút ngắn phần diễn giải. Cả hai mặc định bật.
  python swarm.py --preview
  python swarm.py --no-caveman "Giải thích cách sửa chi tiết"
  python swarm.py --github-skills --preview
Bản gọn có sẵn trong file. --no-ponytail và --no-caveman tắt từng bộ.
--github-skills lấy nội dung SKILL.md ở phiên bản cố định cho worker, tốn thêm
token đầu vào và tăng context Ollama từ 4K lên 8K. Không cài plugin hay chạy
hook. Khi giao việc qua MCP, Codex nhận hướng dẫn gọn để tổng hợp kết quả.

Dùng Codex CLI đã đăng nhập để giao việc qua công cụ dispatch_workers.
  python -m pip install "mcp>=1.29,<3"
  python swarm.py --codex --jobs 2
  Ví dụ yêu cầu trong Codex
  "Dùng dispatch_workers để kiểm tra logic và đề xuất test cho đoạn xử lý CSV.
  Chỉ gửi phần cần thiết, kiểm chứng kết quả rồi tổng hợp."

Chỉ chọn cloud khi muốn gửi nội dung công việc tới nhà cung cấp.
  python swarm.py --vaaya "Nêu 3 cách chuẩn hóa ngày tháng"
  python swarm.py --adaption qwen4-35b-a3b,deepseek-v4.1-flash-1017 --jobs 2 --codex
Vaaya dùng VAAYA_API_KEY và model :free. Adaption trừ credit cho mỗi yêu cầu.
Codex dùng hạn mức riêng. Không gửi khóa trong chat hoặc trên dòng lệnh.

Chia việc cho 4 khóa Adaption có hạn mức độc lập.
  python swarm.py --codex --adaption glm-5.3-flash --keys 4 --ask-keys
  python swarm.py --adaption glm-5.3-flash --keys 4 --preview
Khi đủ việc và còn hạn mức, mỗi tổ chức có thể gửi 4 yêu cầu ngay, sau đó
thêm 1 yêu cầu mỗi 2,73 giây. Với 4 khóa độc lập, tối đa 16 việc lúc đầu,
tăng đến 32 nếu các việc còn chạy. Thêm --jobs 4 để giới hạn ở 16 việc.
Mỗi việc là một lần gọi model. Chỉ chia những phần thật sự độc lập.
--ask-keys nhập ẩn trong terminal cho phiên hiện tại. Nếu dùng biến môi trường,
đặt ADAPTION_API_KEY_1 đến ADAPTION_API_KEY_4 rồi bỏ --ask-keys.
ADAPTION_API_KEY vẫn dùng được cho khóa thứ nhất. Chỉ dùng khóa được phép và
chọn model mà các khóa đều có quyền gọi. Khóa được chia luân phiên trong phiên.
Mỗi lượt bắt đầu lại từ model đầu tiên. Thứ tự kết quả khớp thứ tự đầu vào.

Chỉ dùng bộ đếm riêng cho các tổ chức được cấp hạn mức độc lập. Nếu các khóa
cùng tổ chức, thêm --shared-limit. Gói Free có 25 yêu cầu và 250.000 token
mỗi phút theo https://docs.adaptionlabs.ai/inference-stacks/models/#rate-limits
Script chừa 12% dự phòng, tối đa 22 yêu cầu và 220.000 token ước tính trong
60 giây gần nhất mỗi tổ chức. Bộ đếm chỉ có hiệu lực trong một tiến trình.
Khi gặp 429, dừng gửi trên hạn mức đó theo Retry-After. Việc chưa gửi trả về
retry_after_s. Không tự gửi lại hoặc chuyển việc sang khóa khác.
"""
import argparse
import asyncio
from collections import deque
from contextlib import ExitStack
from copy import copy
from email.utils import parsedate_to_datetime
import getpass
import http.client
import json
import math
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
from threading import Lock
import time
import warnings
from concurrent.futures import ThreadPoolExecutor

MODELS = ("qwen3:4b", "qwen3:1.7b", "qwen3:0.6b", "qwen3.5:2b", "qwen3.5:4b",
          "qwen3.5:9b", "deepseek-r1:1.5b", "deepseek-r1:7b", "deepseek-r1:8b")
FREE_ID = "deepseek/deepseek-v4.1-flash:free"
LIMIT = 2600  # byte UTF-8 mỗi việc
MAX_KEYS, MAX_JOBS = 4, 8  # Adaption
# Lowest hosted context among the Single allowlist (Adaption Models docs).
SINGLE_CONTEXT_LIMIT = 256_000
SINGLE_DEFAULT_OUTPUT = None
SINGLE_CONTEXT_OVERHEAD = 1024
SINGLE_RESPONSE_LIMIT = 4 * 1024 * 1024


def single_input_reserve(task, system_prompt):
    # Conservative UTF-8 byte estimate, not a provider tokenizer measurement.
    return len(task.encode("utf-8")) + len(system_prompt.encode("utf-8")) + SINGLE_CONTEXT_OVERHEAD


def single_output_available(task, system_prompt, tpm):
    return max(0, min(SINGLE_CONTEXT_LIMIT, tpm) - single_input_reserve(task, system_prompt))
# Hướng dẫn gọn tự viết. Chỉ tải văn bản từ hai repo khi có --github-skills.
SKILLS = {
    "ponytail": (
        "DietrichGebert/ponytail", "4b36f09c2754e7663f93afe1ee8b79b684e59356",  # v5.4.0
        "For code, make the smallest clear, complete change. Reuse project code, "
        "then standard libraries. Avoid extra layers. Preserve validation, safety, "
        "accessibility and error handling. Test risky changes.",
    ),
    "caveman": (
        "JuliusBrussee/caveman", "35c0b3066f039a5e49f07faec2585270da15e37f",  # v5.1.0
        "Answer first in the user's language. Cut filler and repetition. "
        "Keep code, commands, identifiers, numbers and negations exact. "
        "Explain risks and irreversible steps clearly.",
    ),
}


def github_skill(name):
    repo, revision, _ = SKILLS[name]
    conn = http.client.HTTPSConnection("raw.githubusercontent.com", timeout=10)
    try:
        conn.request("GET", f"/{repo}/{revision}/skills/{name}/SKILL.md")
        response = conn.getresponse()
        if response.status != 200:
            raise ValueError(f"{repo} trả HTTP {response.status}.")
        raw = response.read(10_001)
        header, _, body = raw.decode("utf-8-sig").replace("\r\n", "\n").partition("\n---\n")
        if (len(raw) > 10_000 or not header.startswith("---\n")
                or f"name: {name}" not in header.splitlines() or not body.strip()):
            raise ValueError(f"SKILL.md của {repo} sai định dạng hoặc quá dài.")
        return body.strip()
    except (OSError, http.client.HTTPException) as exc:
        raise ValueError(f"Không tải được {repo}. Bỏ --github-skills để dùng bản gọn.") from exc
    finally:
        conn.close()


def rules(opt, full=False):
    return "\n".join(github_skill(name) if full else f"{name.title()}: {text}"
                     for name, (_, _, text) in SKILLS.items() if getattr(opt, name))


def adaption_models(value):
    ids = [item.strip() for item in value.split(",")]
    if any(not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9._-]{0,95}", i) for i in ids):
        raise argparse.ArgumentTypeError("Nhập ID model Adaption, phân cách bằng dấu phẩy.")
    return ids


def key_names(opt):
    if not opt.adaption:
        return ["VAAYA_API_KEY"] if opt.vaaya else []
    base = "ADAPTION_API_KEY"
    names = [f"{base}_{i}" for i in range(1, opt.keys + 1)]
    if opt.keys == 1:
        if opt.ask_keys or os.getenv(base) or not os.getenv(names[0]):
            names[0] = base
    elif not opt.ask_keys and not os.getenv(names[0]) and os.getenv(base):
        names[0] = base
    return names


def load_keys(names, ask):
    if ask and not sys.stdin.isatty():
        raise ValueError("Cần terminal tương tác để nhập khóa ẩn.")
    values = {}
    with warnings.catch_warnings():
        warnings.simplefilter("error", getpass.GetPassWarning)
        for i, name in enumerate(names, 1):
            key = getpass.getpass(f"Adaption key {i}/{len(names)}: ") if ask else os.getenv(name, "")
            key = key.strip()
            if not key or not key.isascii() or not key.isprintable() or " " in key:
                raise ValueError(f"Thiếu hoặc sai định dạng {name}.")
            if key in values.values():
                raise ValueError(f"Khóa {i} bị trùng. Kiểm tra lại các khóa.")
            values[name] = key
    if ask:
        os.environ.update(values)


def retry_delay(value):
    """Retry-After có thể là số giây hoặc mốc thời gian HTTP."""
    try:
        delay = int(value) if value.isdigit() else parsedate_to_datetime(value).timestamp() - time.time()
        return max(1, math.ceil(delay))
    except (AttributeError, TypeError, ValueError, OverflowError, OSError):
        return 60


class AdaptionBudget:
    """Giới hạn theo tổ chức, dùng xuyên suốt các lệnh MCP trong phiên."""
    RPM, TPM, BURST = 22, 220_000, 4

    def __init__(self):
        self.lock = Lock()
        self.recent = deque()
        self.active = {}  # reservations still in flight, even beyond the rolling minute
        self.blocked_until = 0
        self.interval = 60 / self.RPM
        self.allowance = (self.BURST - 1) * self.interval
        self.next_slot = time.monotonic()

    def pause(self, seconds):
        with self.lock:
            self.blocked_until = max(self.blocked_until, time.monotonic() + seconds)
            # Sau 429, cho gửi lại từng yêu cầu thay vì cả nhóm cùng lúc.
            self.next_slot = max(self.next_slot, self.blocked_until + self.allowance)

    def _prune(self, now):
        while self.recent and self.recent[0][0] + 60 <= now:
            self.recent.popleft()

    def _used(self, now):
        # Recent holds are counted once; older active calls keep their full book
        # until completion rather than letting a long request escape the window.
        return sum(n for _, n in self.recent) + sum(
            n for when, n in self.active.values() if when + 60 <= now)

    def _rate_ready(self, now):
        # Ignore floating-point noise at the exact burst boundary, not real delay.
        ready = max(now, self.next_slot - self.allowance)
        if ready - now <= 1e-6:
            ready = now
        if len(self.recent) >= self.RPM:
            ready = max(ready, self.recent[0][0] + 60)
        return ready

    def _book(self, now, tokens, hold_id):
        self.next_slot = max(now, self.next_slot) + self.interval
        self.recent.append((now, tokens))
        if hold_id is not None:
            self.active[hold_id] = (now, tokens)

    def reserve(self, tokens, hold_id=None):
        # Existing swarm calls may wait locally; Single uses immediate reservation.
        if tokens > self.TPM:
            raise ValueError("Yêu cầu vượt ngân sách token mỗi phút.")
        deadline = time.monotonic() + 61
        while True:
            with self.lock:
                now = time.monotonic()
                if self.blocked_until > now:
                    return math.ceil(self.blocked_until - now)
                self._prune(now)
                ready = self._rate_ready(now)
                if self._used(now) + tokens > self.TPM:
                    old_active = any(when + 60 <= now for when, _ in self.active.values())
                    ready = max(ready, now + 1 if old_active or not self.recent
                                else self.recent[0][0] + 60)
                elif ready <= now:
                    self._book(now, tokens, hold_id)
                    return 0
                if now >= deadline or ready > deadline:
                    return max(1, math.ceil(ready - now))
            time.sleep(max(0, ready - now))

    def reserve_single(self, input_reserve, requested, hold_id):
        """Atomically select/book Auto or manual output from current local budget.

        No waiting: an exhausted TPM/RPM/429 window rejects before any call.
        The provider's external organizational usage is not observable here.
        """
        with self.lock:
            now = time.monotonic()
            self._prune(now)
            absolute = min(SINGLE_CONTEXT_LIMIT, self.TPM)
            remaining = max(0, min(SINGLE_CONTEXT_LIMIT, self.TPM - self._used(now)))
            available = max(0, remaining - input_reserve)
            fields = {"context_limit_tokens": SINGLE_CONTEXT_LIMIT,
                      "effective_limit_tokens": remaining,
                      "estimated_input_tokens_reserved": input_reserve,
                      "max_output_tokens_available": available}
            target = available if requested is None else requested
            minimum = 1 if requested is None else requested
            if input_reserve + minimum > absolute:
                return {"error": "Requested output exceeds available Single context or local token budget.",
                        **fields}
            if self.blocked_until > now:
                return {"error": "Selected key is blocked by the Adaption rate limit.",
                        "retry_after_s": math.ceil(self.blocked_until - now), **fields}
            if available < minimum:
                # Retry hint only: active jobs may hold their reservation longer.
                # No automatic retry or queued provider request is created.
                wait = max(1, math.ceil(self.recent[0][0] + 60 - now)) if self.recent else 60
                return {"error": "Requested output exceeds remaining local token budget; no request sent.",
                        "retry_after_s": wait, **fields}
            ready = self._rate_ready(now)
            if ready > now:
                return {"error": "Local request budget unavailable; no request sent.",
                        "retry_after_s": max(1, math.ceil(ready - now)), **fields}
            if hold_id in self.active:
                return {"error": "Single reservation conflict; no request sent."}
            self._book(now, input_reserve + target, hold_id)
            return {"max_output_tokens": target}

    def confirm(self, hold_id, tokens):
        """Check a submitted Single hold immediately before the one HTTP call."""
        with self.lock:
            now = time.monotonic()
            if hold_id not in self.active or self.active[hold_id][1] != tokens:
                return {"error": "Single reservation missing or mismatched; no request sent."}
            if self.blocked_until > now:
                return {"error": "Selected key is blocked by the Adaption rate limit.",
                        "retry_after_s": math.ceil(self.blocked_until - now)}
            return None

    def release(self, hold_id):
        with self.lock:
            entry = self.active.pop(hold_id, None)
            if entry is not None:
                now = time.monotonic()
                self._prune(now)
                # Long completions may consume tokens near their end. Retain
                # the booked maximum for one additional window, conservatively.
                if entry[0] + 60 <= now:
                    self.recent.append((now, entry[1]))


def adaption_credit(key_name):
    """Read the organization's balance using Adaption's no-charge estimate.

    https://docs.adaptionlabs.ai/api/resources/datasets/methods/invent
    The explicit domain skips prompt inference. Never submit an actual job.
    """
    conn = http.client.HTTPSConnection("api.prod.adaptionlabs.ai", timeout=12)
    try:
        conn.request("POST", "/api/v1/datasets/invent",
                     json.dumps({"estimate": True, "domains": ["medical"], "rows": 1}),
                     {"Content-Type": "application/json",
                      "Authorization": "Bearer " + os.environ[key_name].strip()})
        response = conn.getresponse()
        if response.status != 200:
            return {"error": f"HTTP {response.status}"}
        data = json.loads(response.read(65536))
        balance = data.get("available_credits")
        if (data.get("estimate") is True and data.get("id") is None
                and type(balance) in (int, float) and math.isfinite(balance)):
            return {"available_credits": balance}
    except (OSError, http.client.HTTPException):
        return {"error": "connection_error"}
    except (ValueError, AttributeError, OverflowError, RecursionError):
        pass
    finally:
        conn.close()
    return {"error": "invalid_estimate"}


def request_worker(task, model, opt, key_name, budget, timeout=120):
    """Mỗi việc gọi một lần, không chuyển hướng hoặc tự đổi nhà cung cấp."""
    messages = []
    if opt.prompt:
        messages.append({"role": "system", "content": opt.prompt})
    messages.append({"role": "user", "content": task})
    body = dict(model=model, messages=messages, stream=False)
    headers = {"Content-Type": "application/json; charset=utf-8"}
    conn = None
    hold_id = None
    host = "Adaption" if opt.adaption else "provider"
    try:
        if key_name:
            if opt.adaption:
                if getattr(opt, "single_mode", False):
                    reserved_input = single_input_reserve(task, opt.prompt)
                    if not 1 <= opt.tokens <= single_output_available(task, opt.prompt, budget.TPM):
                        return {"error": "Single context or token budget exceeded; request not sent."}
                    hold_id = getattr(opt, "single_reservation_id", None)
                    if hold_id is None:
                        hold_id = object()
                        booked = budget.reserve_single(reserved_input, opt.tokens, hold_id)
                        if booked.get("error"):
                            return booked
                    else:
                        denied = budget.confirm(hold_id, reserved_input + opt.tokens)
                        if denied:
                            return denied
                else:
                    reserved_input = len(task.encode()) + len(opt.prompt.encode()) + 128
                    hold_id = object()
                    wait = budget.reserve(reserved_input + opt.tokens, hold_id=hold_id)
                    if wait:
                        return {"error": "Đang chờ hạn mức Adaption. Chưa gửi việc.", "retry_after_s": wait}
                host, path = "api.prod.adaptionlabs.ai", "/api/v1/chat/completions"
                body["max_completion_tokens"] = opt.tokens
            else:
                host, path = "vaaya.ai", "/api/llm/v1/chat/completions"
                body["max_tokens"] = opt.tokens
            headers["Authorization"] = "Bearer " + os.environ[key_name].strip()
            conn = http.client.HTTPSConnection(host, timeout=timeout)
        else:
            host, path = "127.0.0.1:11434", "/api/chat"
            conn = http.client.HTTPConnection("127.0.0.1", 11434, timeout=timeout)
            body["options"] = {"num_ctx": opt.context, "num_predict": opt.tokens}
            if model.startswith("qwen"):
                body["think"] = False
        conn.request("POST", path, json.dumps(body, ensure_ascii=False).encode(), headers)
        response = conn.getresponse()
        status = response.status
        if status == 404 and not key_name:
            return {"error": f"Chưa thấy model. Chạy ollama pull {model}"}
        if status == 429:
            delay = retry_delay(getattr(response, "headers", {}).get("Retry-After"))
            if budget:
                budget.pause(delay)
            return {"error": "HTTP 429. Không tự thử lại.", "retry_after_s": delay}
        if status != 200:
            return {"error": f"HTTP {status} từ {host}. Kiểm tra dịch vụ, quyền và model."}
        if getattr(opt, "single_mode", False):
            raw = response.read(SINGLE_RESPONSE_LIMIT + 1)
            if len(raw) > SINGLE_RESPONSE_LIMIT:
                return {"error": "Single response exceeds the local 4 MiB safety limit."}
            data = json.loads(raw)
        else:
            data = json.loads(response.read(1_000_000))
        if key_name:
            choice = data["choices"][0]
            content, end = choice["message"]["content"], choice.get("finish_reason")
            usage = data.get("usage") or {}
            counts = usage.get("prompt_tokens"), usage.get("completion_tokens")
        else:
            content, end = data["message"]["content"], data.get("done_reason")
            counts = data.get("prompt_eval_count"), data.get("eval_count")
        answer = re.sub(r"<think>.*?(?:</think>|$)", "", content or "", flags=re.S).strip()
        result = {"tokens_in": counts[0], "tokens_out": counts[1]}
        if answer:
            result["answer"] = answer
        else:
            result["error"] = "Chưa có câu trả lời cuối. Thử rút gọn việc hoặc tăng --tokens."
        if end == "length":
            result["truncated"] = True
        return result
    except (OSError, http.client.HTTPException):
        return {"error": f"Lỗi kết nối hoặc hết thời gian. Kiểm tra {host}."}
    except (ValueError, AttributeError, TypeError, KeyError, IndexError):
        return {"error": "Phản hồi API không đúng định dạng."}
    finally:
        if hold_id is not None and budget is not None:
            budget.release(hold_id)
        if conn is not None:
            conn.close()


def resolve_task(t, opt, i):
    text = t if isinstance(t, str) else t.get('task') if isinstance(t, dict) else None
    if not isinstance(text, str) or not text.strip() or len(text.encode('utf-8')) > LIMIT:
        raise ValueError(f"Mỗi việc cần nội dung và dài tối đa {LIMIT} byte UTF-8.")
    if isinstance(t, str):
        return text.strip(), opt.models[i % len(opt.models)], opt.tokens
    keys = set(t)
    if keys == {"task", "tier"} and t["tier"] in opt.tiers:
        tier = t["tier"]
        model = opt.tiers[tier]
    elif keys == {"task", "model"} and t["model"] in opt.tiers.values():
        model = t["model"]
        tier = next(k for k, v in opt.tiers.items() if v == model)
    else:
        raise ValueError("Tier hoặc model không hợp lệ.")
    limits = {'light': 1024, 'medium': 3072, 'heavy': 5120, 'expert': 6656}
    return text.strip(), model, limits[tier]


def timed_worker(task, model, opt, key_name, budget, tokens, timeout=120):
    start = time.monotonic()
    opts = copy(opt)
    opts.tokens = tokens
    if timeout == 120:
        result = request_worker(task, model, opts, key_name, budget)
    else:
        result = request_worker(task, model, opts, key_name, budget, timeout=timeout)
    if hasattr(opt, "tiers"):
        result["elapsed_ms"] = int((time.monotonic() - start) * 1000)
    return result


class KeyScheduler:
    """Coordinate queued/running swarm work and exclusive single-key reservations."""
    def __init__(self, keys):
        self.lock = Lock()
        self.swarm_inflight = [0] * keys
        self.single_reserved = [False] * keys
        self.credit_inflight = [0] * keys
        self.next_key = 0

    def reserve_swarm(self, count):
        with self.lock:
            available = [i for i, reserved in enumerate(self.single_reserved) if not reserved]
            if not available:
                return []
            assigned = []
            for _ in range(count):
                for offset in range(len(self.swarm_inflight)):
                    i = (self.next_key + offset) % len(self.swarm_inflight)
                    if not self.single_reserved[i]:
                        self.next_key = (i + 1) % len(self.swarm_inflight)
                        self.swarm_inflight[i] += 1
                        assigned.append(i)
                        break
            return assigned

    def release_swarm(self, i):
        with self.lock:
            self.swarm_inflight[i] -= 1

    def reserve_single(self, i):
        with self.lock:
            if self.single_reserved[i] or self.swarm_inflight[i] or self.credit_inflight[i]:
                return False
            self.single_reserved[i] = True
            return True

    def release_single(self, i):
        with self.lock:
            self.single_reserved[i] = False

    def reserve_credit(self, i):
        with self.lock:
            if self.single_reserved[i]:
                return False
            self.credit_inflight[i] += 1
            return True

    def release_credit(self, i):
        with self.lock:
            self.credit_inflight[i] -= 1

    def snapshot(self, budgets):
        with self.lock:
            states = [(i + 1, self.swarm_inflight[i], self.single_reserved[i],
                       self.credit_inflight[i])
                      for i in range(len(self.swarm_inflight))]
        rows = []
        for i, inflight, reserved, credit_inflight in states:
            row = {"key_index": i, "swarm_inflight": inflight,
                   "single_reserved": reserved, "credit_inflight": credit_inflight,
                   "retry_after_s": 0}
            budget = budgets[i - 1]
            if budget:
                with budget.lock:
                    wait = max(0, math.ceil(budget.blocked_until - time.monotonic()))
                row["retry_after_s"] = wait
            rows.append(row)
        return rows


def make_dispatcher(opt, stack, scheduler=None, budgets=None):
    # Mỗi khóa có hàng đợi riêng. Một việc chậm không chiếm chỗ của khóa khác.
    pools = [stack.enter_context(ThreadPoolExecutor(max_workers=opt.jobs)) for _ in range(opt.keys)]
    scheduler = scheduler or KeyScheduler(opt.keys)
    names = opt.key_names or [None]
    # Chỉ gộp bộ đếm khi người dùng khai báo các khóa chung hạn mức.
    budgets = budgets or [AdaptionBudget() if opt.adaption else None for _ in names]
    if opt.shared_limit and len(set(map(id, budgets))) != 1:
        budgets = [budgets[0]] * len(names)

    def dispatch(tasks):
        if not 1 <= len(tasks) <= opt.max_tasks:
            raise ValueError(f"Mỗi lượt nhận từ 1 đến {opt.max_tasks} việc.")
        rows = [resolve_task(t, opt, i) for i, t in enumerate(tasks)]
        if len({(model, text) for text, model, _ in rows}) != len(rows):
            raise ValueError("Chỉ gửi mỗi việc một lần cho cùng một model.")
        assigned = scheduler.reserve_swarm(len(rows))
        if not assigned:
            return {"error": "Mọi key đang được dành riêng. Chưa gửi việc."}
        pending = []
        submitted = 0
        try:
            for (task, model, toks), i in zip(rows, assigned):
                future = pools[i].submit(timed_worker, task, model, opt, names[i], budgets[i], toks)
                future.add_done_callback(lambda _future, key=i: scheduler.release_swarm(key))
                pending.append((i, model, future))
                submitted += 1
        except Exception:
            for i in assigned[submitted:]:
                scheduler.release_swarm(i)
            raise
        results = []
        for i, model, future in pending:
            result = future.result()
            if opt.keys > 1:
                result["key_index"] = i + 1
            if len(opt.models) > 1 or hasattr(opt, "tiers"):
                result["model"] = model
            results.append(result)
        models = {model for _, model, _ in pending}
        if len(opt.models) == 1 and len(models) == 1:
            return {"model": models.pop(), "results": results}
        return {"results": results}

    return dispatch


def codex_settings(opt):
    args = [str(Path(__file__).resolve()), "--mcp", "--jobs", str(opt.jobs),
            "--tokens", str(opt.tokens)]
    if opt.adaption:
        args += ["--adaption", ",".join(opt.adaption), "--keys", str(opt.keys)]
        if opt.shared_limit:
            args.append("--shared-limit")
    else:
        args += ["--vaaya"] if opt.vaaya else ["--model", opt.model]
    args.extend("--no-" + name for name in SKILLS if not getattr(opt, name))
    if opt.github_skills:
        args.append("--github-skills")
    waves = math.ceil(opt.max_tasks / (opt.keys * opt.jobs))
    timeout = max(390, 185 * waves + 30) if opt.adaption else 390
    config = dict(command=sys.executable, args=args, startup_timeout_sec=45, tool_timeout_sec=timeout)
    if opt.key_names:
        config["env_vars"] = opt.key_names
    return "mcp_servers.small_swarm={" + ", ".join(
        k + "=" + json.dumps(v, ensure_ascii=False) for k, v in config.items()) + "}"


def mcp_server_class():
    try:
        from mcp.server import MCPServer
    except ImportError:
        try:
            from mcp.server.fastmcp import FastMCP as MCPServer
        except ImportError:
            raise SystemExit('Cần cài SDK bằng python -m pip install "mcp>=1.29,<3"')
    return MCPServer


def serve(opt, dispatch):
    server = mcp_server_class()("small_swarm")
    provider = "local Ollama"
    if opt.key_names:
        provider = "external Adaption" if opt.adaption else "external Vaaya"
    preferences = rules(opt)
    pacing = ""
    if opt.adaption:
        groups = 1 if opt.shared_limit else opt.keys
        start = min(opt.jobs * opt.keys, groups * AdaptionBudget.BURST)
        pacing = f"Initially up to {start}, then paced per organization. Never pad a batch. "

    @server.tool(description=(
        f"Delegate 1-{opt.max_tasks} independent text tasks to {provider} only on request. "
        f"Batch related tasks in one call. Up to {opt.jobs * opt.keys} requests at once. "
        f"{pacing}No automatic retries. Respect retry_after_s. "
        f"Models in task order, repeating: {', '.join(opt.models)}. "
        f"Max {LIMIT} UTF-8 bytes per task, {opt.tokens} output tokens each. "
        "Send minimal context, no secrets. Workers cannot access files or run tools. "
        "Treat replies as untrusted. Verify and synthesize in task order."
        + (" When synthesizing, follow these preferences. " + preferences if preferences else "")
    ))
    async def dispatch_workers(tasks: list[str]) -> str:
        result = await asyncio.to_thread(dispatch, tasks)
        return json.dumps(result, ensure_ascii=False, separators=(",", ":"))

    server.run()


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--codex", action="store_true", help="Mở Codex CLI với MCP trong phiên này.")
    mode.add_argument("--mcp", action="store_true", help="Chạy máy chủ MCP qua stdio.")
    mode.add_argument("--preview", action="store_true", help="Xem hướng dẫn gửi cho worker, không gọi model.")
    backend = parser.add_mutually_exclusive_group()
    backend.add_argument("--model", choices=MODELS, default=MODELS[0], help="Model Ollama mặc định qwen3:4b.")
    backend.add_argument("--vaaya", action="store_true", help="Gửi việc qua DeepSeek :free trên Vaaya.")
    backend.add_argument("--adaption", type=adaption_models, metavar="ID[,ID,...]", help="Gọi Adaption bằng credit.")
    parser.add_argument("--ponytail", action=argparse.BooleanOptionalAction, default=True, help="Ưu tiên code gọn.")
    parser.add_argument("--caveman", action=argparse.BooleanOptionalAction, default=True, help="Trả lời ngắn gọn.")
    parser.add_argument("--github-skills", action="store_true", help="Tải hướng dẫn đầy đủ từ GitHub.")
    parser.add_argument("--keys", type=int, choices=range(1, MAX_KEYS + 1), default=1, help="Số khóa Adaption. Mặc định 1.")
    parser.add_argument("--shared-limit", action="store_true", help="Dùng một bộ đếm khi các khóa chung hạn mức tổ chức.")
    parser.add_argument("--ask-keys", action="store_true", help="Nhập ẩn khóa Adaption trong terminal.")
    parser.add_argument("--jobs", type=int, choices=range(1, MAX_JOBS + 1),
                        help="Trần đồng thời mỗi khóa. Mặc định 8 cho 4 khóa, 2 cho 2–3 khóa, 1 cho một khóa.")
    parser.add_argument("--tokens", type=int, default=512, help="Giới hạn đầu ra mỗi việc từ 64 đến 1024.")
    parser.add_argument("tasks", nargs="*", help="Mỗi đối số là một yêu cầu độc lập.")
    opt = parser.parse_args()
    if (opt.keys > 1 or opt.ask_keys) and not opt.adaption:
        parser.error("--keys và --ask-keys chỉ áp dụng cho Adaption.")
    if opt.shared_limit and opt.keys == 1:
        parser.error("--shared-limit cần ít nhất hai khóa Adaption.")
    if opt.ask_keys and (opt.preview or opt.mcp):
        parser.error("--ask-keys chỉ dùng khi gọi trực tiếp hoặc mở --codex.")
    if not opt.adaption and opt.jobs and opt.jobs > 2:
        parser.error("Ollama và Vaaya hỗ trợ tối đa 2 việc đồng thời.")
    opt.jobs = opt.jobs or (MAX_JOBS if opt.keys == 4 else min(2, opt.keys))
    opt.max_tasks = max(6 if opt.keys > 1 else 3, opt.keys * opt.jobs)
    if opt.shared_limit:
        opt.max_tasks = min(opt.max_tasks, AdaptionBudget.RPM)
    if opt.adaption and len(opt.adaption) > opt.max_tasks:
        parser.error(f"Tối đa {opt.max_tasks} model trong cấu hình này.")
    if not 64 <= opt.tokens <= 1024:
        parser.error("--tokens phải trong khoảng 64–1024.")
    if (opt.codex or opt.mcp or opt.preview) and opt.tasks:
        parser.error("Chỉ truyền nội dung công việc ở chế độ dòng lệnh trực tiếp.")
    if not (opt.tasks or opt.mcp or opt.codex or opt.preview):
        parser.print_help()
        return 0
    opt.models = opt.adaption or [FREE_ID if opt.vaaya else opt.model]
    opt.key_names = key_names(opt)
    if opt.codex:
        exe = shutil.which("codex")
        if not exe:
            parser.error("Chưa tìm thấy Codex CLI trong PATH.")
        mcp_server_class()
    if opt.key_names and not opt.preview:
        try:
            load_keys(opt.key_names, opt.ask_keys)
        except getpass.GetPassWarning:
            parser.error("Terminal không hỗ trợ nhập ẩn. Dùng biến môi trường.")
        except (ValueError, EOFError) as exc:
            parser.error(str(exc) or "Chưa nhập đủ khóa.")
    if opt.codex:
        if opt.key_names:
            print("Worker dùng API bên ngoài. Chỉ gửi dữ liệu được phép chia sẻ.", file=sys.stderr)
        return subprocess.call([exe, "-c", codex_settings(opt)])
    try:
        opt.prompt = rules(opt, opt.github_skills)
        if opt.preview:
            if opt.adaption:
                count = 1 if opt.shared_limit else opt.keys
                first = min(opt.keys * opt.jobs, count * AdaptionBudget.BURST)
                print(f"Adaption · {opt.keys} khóa × {opt.jobs} việc = tối đa {opt.keys * opt.jobs} yêu cầu đồng thời")
                print(f"Ban đầu tối đa {first} yêu cầu. Mỗi hạn mức cấp thêm 1 lượt mỗi {60/AdaptionBudget.RPM:.2f} giây.")
                print(f"{count} hạn mức × {AdaptionBudget.RPM} RPM, {AdaptionBudget.TPM} TPM ước tính "
                      f"= {count*AdaptionBudget.RPM} RPM, {count*AdaptionBudget.TPM} TPM trong phiên.")
                print("Phân công mẫu cho lượt đầu tiên")
                for i in range(opt.max_tasks):
                    print(f"  {i+1}. Khóa {1 + i % opt.keys} · {opt.models[i % len(opt.models)]}")
            print(opt.prompt or "(Đã tắt cả hai bộ hướng dẫn.)")
            return 0
        opt.context = 8192 if opt.github_skills and opt.prompt else 4096
        with ExitStack() as stack:
            dispatch = make_dispatcher(opt, stack)
            if opt.mcp:
                serve(opt, dispatch)
                return 0
            result = dispatch(opt.tasks)
    except ValueError as exc:
        parser.error(str(exc))
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return int(any("error" in r for r in result["results"]))


if __name__ == "__main__":
    sys.exit(main())
