"""Idempotent Discord webhook delivery for portal submissions (staff applications, appeals).

The Apps Script portal stores each submission durably first, then hands the finished
Discord payloads to Rosy in its signed doPost reply. Rosy posts them from the VPS,
whose IP is not shared with every other Apps Script project, and reports back.

Guarantees:
- One checkpoint file per submission id. A re-sent id never creates a second forum
  thread, message, poll or role ping.
- Before each step Rosy records which step is in flight. If Rosy stops mid-request,
  that step's outcome is unknown, so the submission becomes "manual" instead of
  being sent again.
- HTTP 429 and connection failures before a request is sent are retried. 5xx,
  timeouts and other ambiguous failures become "manual" and are never replayed.
- Webhook URLs and message contents are never written to disk or to logs.
"""
import asyncio
import json
import logging
import re
import time
from pathlib import Path

import aiohttp

from rosy_security import atomic_json

log = logging.getLogger(__name__)

ID_RE = re.compile(r"[0-9a-f]{64}")
SNOWFLAKE_RE = re.compile(r"[0-9]{15,20}")
WEBHOOK_RE = re.compile(r"https://(?:discord\.com|discordapp\.com)/api(?:/v10)?/webhooks/[0-9]{15,20}/[A-Za-z0-9._-]{30,200}")
KINDS = {"staff", "appeal"}
FINAL = {"delivered", "manual"}
MAX_STEPS = 60
MAX_STEP_BYTES = 24000
RETENTION = 60 * 86400


class InvalidDelivery(ValueError):
    pass


def validate(item):
    if not isinstance(item, dict):
        raise InvalidDelivery("item")
    did, kind, hook, steps = item.get("id"), item.get("kind"), item.get("webhook"), item.get("steps")
    if not isinstance(did, str) or not ID_RE.fullmatch(did):
        raise InvalidDelivery("id")
    if kind not in KINDS:
        raise InvalidDelivery("kind")
    if not isinstance(hook, str) or not WEBHOOK_RE.fullmatch(hook):
        raise InvalidDelivery("webhook")
    if not isinstance(steps, list) or not 1 <= len(steps) <= MAX_STEPS:
        raise InvalidDelivery("steps")
    for step in steps:
        if not isinstance(step, dict) or len(json.dumps(step, ensure_ascii=False).encode()) > MAX_STEP_BYTES:
            raise InvalidDelivery("step")
    thread_id, skip = item.get("thread_id"), item.get("skip", 0)
    if thread_id is not None and (not isinstance(thread_id, str) or not SNOWFLAKE_RE.fullmatch(thread_id)):
        raise InvalidDelivery("thread_id")
    if type(skip) is not int or not 0 <= skip <= len(steps) or (skip and thread_id is None):
        raise InvalidDelivery("skip")
    return dict(id=did, kind=kind, webhook=hook, steps=steps, thread_id=thread_id, skip=skip)


class DeliveryStore:
    """Checkpoint files. Contains ids, counters and Discord ids only."""

    def __init__(self, directory):
        self.directory = Path(directory)
        self.directory.mkdir(mode=0o700, parents=True, exist_ok=True)
        self.directory.chmod(0o700)

    def path(self, did):
        if not ID_RE.fullmatch(did):
            raise InvalidDelivery("id")
        return self.directory / (did + ".json")

    def load(self, did):
        path = self.path(did)
        if not path.exists():
            return None
        with path.open(encoding="utf-8") as f:
            return json.load(f)

    def save(self, state):
        state["updated"] = int(time.time())
        atomic_json(self.path(state["id"]), state)

    def recover(self):
        """After a restart, a step that was in flight has an unknown outcome."""
        recovered = 0
        for path in self.directory.glob("*.json"):
            try:
                with path.open(encoding="utf-8") as f:
                    state = json.load(f)
                if state.get("status") == "working" and state.get("inflight") is not None:
                    state.update(status="manual", reason="crash_inflight", inflight=None)
                    self.save(state)
                    recovered += 1
            except (OSError, ValueError, KeyError):
                log.warning("Rosehaven delivery checkpoint unreadable; left untouched")
        return recovered

    def prune(self, now=None):
        now = int(time.time()) if now is None else now
        for path in self.directory.glob("*.json"):
            try:
                with path.open(encoding="utf-8") as f:
                    state = json.load(f)
                if state.get("status") in FINAL and state.get("updated", now) < now - RETENTION:
                    path.unlink()
            except (OSError, ValueError):
                continue


def report(state):
    out = dict(id=state["id"], status=state["status"], thread_id=state.get("thread_id"),
               sent=state.get("sent", 0), messages=list(state.get("messages", [])))
    if state.get("reason"):
        out["reason"] = state["reason"]
    return out


class Manager:
    """Receives handoffs from the portal bridge and delivers them one at a time."""

    def __init__(self, store, session_factory=None, sleep=asyncio.sleep, max_rate_wait=1800):
        self.store = store
        self.queue = asyncio.Queue()
        self.active = set()
        self.reports = {}
        self.session_factory = session_factory or (lambda: aiohttp.ClientSession(
            timeout=aiohttp.ClientTimeout(total=30, sock_connect=10)))
        self.sleep = sleep
        self.max_rate_wait = max_rate_wait

    def accept(self, items):
        """Called with the portal's deliveries list. Never raises."""
        for raw in items[:8] if isinstance(items, list) else []:
            try:
                item = validate(raw)
            except InvalidDelivery as exc:
                did = raw.get("id") if isinstance(raw, dict) else None
                log.warning("Rejected malformed Rosehaven delivery (%s)", exc.args[0])
                # Only for an id Rosy has never started; a started one keeps its own state.
                if (isinstance(did, str) and ID_RE.fullmatch(did) and did not in self.active
                        and did not in self.reports and not self.store.path(did).exists()):
                    self.reports[did] = dict(id=did, status="manual", reason="invalid",
                                             thread_id=None, sent=0, messages=[])
                continue
            try:
                state = self.store.load(item["id"])
            except (OSError, ValueError):
                log.warning("Rosehaven delivery checkpoint unreadable; marked for manual review")
                self.reports[item["id"]] = dict(id=item["id"], status="manual", reason="checkpoint",
                                                thread_id=None, sent=0, messages=[])
                continue
            if state and state["status"] in FINAL:
                self.reports[item["id"]] = report(state)
                continue
            if item["id"] in self.active:
                self.reports[item["id"]] = report(state) if state else dict(
                    id=item["id"], status="working", thread_id=item["thread_id"], sent=item["skip"], messages=[])
                continue
            if state is None:
                state = dict(id=item["id"], kind=item["kind"], status="working", thread_id=item["thread_id"],
                             sent=item["skip"], total=len(item["steps"]), messages=[], inflight=None,
                             created=int(time.time()))
                self.store.save(state)
            self.active.add(item["id"])
            self.reports[item["id"]] = report(state)
            self.queue.put_nowait(item)
            log.info("Rosehaven delivery accepted (%s, %d steps)", item["kind"], len(item["steps"]))

    def has_final_reports(self):
        return any(r["status"] in FINAL for r in self.reports.values())

    def take_reports(self):
        out, self.reports = list(self.reports.values()), {}
        return out

    def restore_reports(self, reports):
        for r in reports:
            self.reports.setdefault(r["id"], r)

    async def run(self):
        recovered = await asyncio.to_thread(self.store.recover)
        if recovered:
            log.warning("Rosehaven deliveries interrupted by a restart: %d marked for manual review", recovered)
        last_prune = 0
        async with self.session_factory() as session:
            while True:
                item = await self.queue.get()
                try:
                    state = await self.deliver(session, item)
                    self.reports[item["id"]] = report(state)
                except Exception as exc:
                    log.warning("Rosehaven delivery stopped (%s)", type(exc).__name__)
                finally:
                    self.active.discard(item["id"])
                if time.monotonic() - last_prune > 3600:
                    await asyncio.to_thread(self.store.prune)
                    last_prune = time.monotonic()

    async def deliver(self, session, item):
        state = self.store.load(item["id"])
        if state["status"] in FINAL:
            return state
        if state.get("inflight") is not None:
            state.update(status="manual", reason="crash_inflight", inflight=None)
            self.store.save(state)
            return state
        steps = item["steps"]
        rate_waited = 0.0
        while state["sent"] < len(steps):
            index = state["sent"]
            url = item["webhook"] + "?wait=true"
            if state.get("thread_id"):
                url += "&thread_id=" + state["thread_id"]
            state["inflight"] = index
            self.store.save(state)
            outcome, data, delay = await self.post(session, url, steps[index])
            if outcome == "retry":
                # Discord did not process the request; nothing was posted.
                state["inflight"] = None
                self.store.save(state)
                rate_waited += delay
                if rate_waited > self.max_rate_wait:
                    state.update(status="manual", reason="rate_limited")
                    self.store.save(state)
                    log.warning("Rosehaven delivery rate limited too long; marked for manual review")
                    return state
                await self.sleep(delay)
                continue
            if outcome != "ok":
                state.update(status="manual", reason=outcome, inflight=None)
                self.store.save(state)
                log.warning("Rosehaven delivery needs manual review (%s, step %d of %d)",
                            outcome, index + 1, len(steps))
                return state
            message_id = str(data.get("id", ""))
            if index == 0 and not state.get("thread_id") and "thread_name" in steps[0]:
                channel = str(data.get("channel_id", ""))
                if SNOWFLAKE_RE.fullmatch(channel):
                    state["thread_id"] = channel
            if SNOWFLAKE_RE.fullmatch(message_id):
                state["messages"].append(message_id)
            state["sent"] = index + 1
            state["inflight"] = None
            self.store.save(state)
            if delay:
                await self.sleep(delay)
        state["status"] = "delivered"
        self.store.save(state)
        log.info("Rosehaven delivery complete (%s, %d messages)", item["kind"], len(steps))
        return state

    async def post(self, session, url, payload):
        """Returns (outcome, json, delay). outcome is ok, retry or a manual-review reason."""
        try:
            async with session.post(url, json=payload, allow_redirects=False) as response:
                status = response.status
                text = await response.text()
                headers = response.headers
        except aiohttp.ClientConnectorError:
            # The connection was never established, so Discord received nothing.
            return "retry", None, 30.0
        except asyncio.TimeoutError:
            return "timeout", None, 0
        except aiohttp.ClientError:
            return "network", None, 0
        try:
            data = json.loads(text) if text else {}
        except ValueError:
            data = {}
        if not isinstance(data, dict):
            data = {}
        if status == 429:
            try:
                delay = float(data.get("retry_after") or headers.get("Retry-After") or 0)
            except (TypeError, ValueError):
                delay = 0
            # A non-JSON 429 is usually a Cloudflare block; wait longer.
            if not data:
                delay = max(delay, 60.0)
            return "retry", None, min(max(delay, 1.0), 300.0) + 0.25
        if 200 <= status < 300 and data.get("id"):
            delay = 0.0
            try:
                if headers.get("X-RateLimit-Remaining") == "0":
                    delay = min(float(headers.get("X-RateLimit-Reset-After", 1)), 60.0) + 0.1
            except (TypeError, ValueError):
                delay = 1.0
            return "ok", data, delay
        if status in (400, 401, 403, 404):
            return "http_%d" % status, None, 0
        if status >= 500:
            return "http_5xx", None, 0
        return "http_%d" % status, None, 0
