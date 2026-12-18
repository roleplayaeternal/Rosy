"""Synthetic tests for the Rosehaven Discord delivery handoff and the portal bridge.

Run: python gate/test_delivery.py
No real Discord or Apps Script request is made; both are local fake servers.
"""
import asyncio
import hashlib
import hmac
import json
import logging
import os
import re
import sys
import tempfile
import time
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from aiohttp import web, ClientSession  # noqa: E402

import rosy_delivery as rd  # noqa: E402
import rosy_gate  # noqa: E402

SID = "ab" * 32
HOOK_PATH = "/api/webhooks/123456789012345678/" + "x" * 68


class FakeDiscord:
    """Records every webhook execution. Scripted responses per call."""

    def __init__(self):
        self.calls = []
        self.script = []
        self.next_id = 900000000000000000

    async def handle(self, request):
        payload = await request.json()
        self.calls.append(dict(query=dict(request.query), payload=payload))
        if self.script:
            action = self.script.pop(0)
            if action == "429json":
                return web.json_response({"retry_after": 0.01, "global": False}, status=429)
            if action == "429html":
                return web.Response(text="<html>cloudflare</html>", status=429, content_type="text/html")
            if action == "500":
                return web.Response(text="oops", status=500)
            if action == "404":
                return web.json_response({"code": 10015}, status=404)
            if action == "hang":
                await asyncio.sleep(5)
        self.next_id += 1
        thread = request.query.get("thread_id") or str(self.next_id)
        return web.json_response({"id": str(self.next_id), "channel_id": thread},
                                 headers={"X-RateLimit-Remaining": "4", "X-RateLimit-Reset-After": "0.1"})


async def serve(handler, path):
    app = web.Application()
    app.router.add_post(path, handler)
    runner = web.AppRunner(app)
    await runner.setup()
    site = web.TCPSite(runner, "127.0.0.1", 0)
    await site.start()
    port = site._server.sockets[0].getsockname()[1]
    return runner, "http://127.0.0.1:%d%s" % (port, path)


def steps(n=4):
    first = {"content": "Application", "thread_name": "Knight — tester", "allowed_mentions": {"parse": []},
             "username": "Rosehaven Recruitment", "flags": 4}
    rest = [{"content": "part %d <@&111111111111111111>" % i,
             "allowed_mentions": {"roles": ["111111111111111111"]}, "flags": 4} for i in range(1, n - 1)]
    poll = {"poll": {"question": {"text": "Accept?"}, "answers": [{"poll_media": {"text": "Yes"}},
                                                                     {"poll_media": {"text": "No"}}],
                     "duration": 168}, "flags": 4}
    return [first] + rest + [poll]


def item(url, n=4, **kw):
    return dict(dict(id=SID, kind="staff", webhook=url, steps=steps(n), thread_id=None, skip=0), **kw)


class DeliveryTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.discord = FakeDiscord()
        self.runner, self.url = await serve(self.discord.handle, HOOK_PATH)
        self.store = rd.DeliveryStore(self.tmp.name)
        self.slept = []

        async def no_sleep(d):
            self.slept.append(d)
        self.manager = rd.Manager(self.store, sleep=no_sleep)
        self.session = ClientSession()

    async def asyncTearDown(self):
        await self.session.close()
        await self.runner.cleanup()
        self.tmp.cleanup()

    def start(self, it):
        self.store.save(dict(id=it["id"], kind=it["kind"], status="working", thread_id=it["thread_id"],
                             sent=it["skip"], total=len(it["steps"]), messages=[], inflight=None))

    async def test_full_delivery_creates_one_thread_and_keeps_payloads(self):
        it = item(self.url)
        self.start(it)
        state = await self.manager.deliver(self.session, it)
        self.assertEqual(state["status"], "delivered")
        self.assertEqual(len(self.discord.calls), 4)
        first = self.discord.calls[0]
        self.assertNotIn("thread_id", first["query"])
        self.assertEqual(first["query"]["wait"], "true")
        thread = state["thread_id"]
        self.assertTrue(re.fullmatch(r"[0-9]{18}", thread))
        for call in self.discord.calls[1:]:
            self.assertEqual(call["query"]["thread_id"], thread)
        # Payloads are forwarded exactly as the portal built them (mentions, poll, flags).
        self.assertEqual([c["payload"] for c in self.discord.calls], it["steps"])
        self.assertEqual(len(state["messages"]), 4)
        # Re-delivery of the same id is a no-op.
        state2 = await self.manager.deliver(self.session, it)
        self.assertEqual(state2["status"], "delivered")
        self.assertEqual(len(self.discord.calls), 4)
        # The checkpoint holds no webhook URL or message text.
        raw = (Path(self.tmp.name) / (SID + ".json")).read_text()
        self.assertNotIn("webhooks", raw)
        self.assertNotIn("Application", raw)

    async def test_rate_limits_are_retried_without_duplicates(self):
        it = item(self.url)
        self.start(it)
        self.discord.script = ["ok", "429json", "429html"]
        state = await self.manager.deliver(self.session, it)
        self.assertEqual(state["status"], "delivered")
        # 4 steps + 2 rejected attempts; each step was accepted exactly once.
        self.assertEqual(len(self.discord.calls), 6)
        self.assertEqual(len(state["messages"]), 4)
        self.assertTrue(any(d >= 60 for d in self.slept), "HTML 429 waits at least 60 s")

    async def test_ambiguous_5xx_goes_to_manual_review_and_is_never_replayed(self):
        it = item(self.url)
        self.start(it)
        self.discord.script = ["ok", "500"]
        state = await self.manager.deliver(self.session, it)
        self.assertEqual((state["status"], state["reason"], state["sent"]), ("manual", "http_5xx", 1))
        self.assertEqual(len(self.discord.calls), 2)
        await self.manager.deliver(self.session, it)
        self.assertEqual(len(self.discord.calls), 2)

    async def test_timeout_is_manual(self):
        it = item(self.url)
        self.start(it)
        self.discord.script = ["hang"]
        async with ClientSession(timeout=__import__("aiohttp").ClientTimeout(total=0.5)) as quick:
            state = await self.manager.deliver(quick, it)
        self.assertEqual((state["status"], state["reason"]), ("manual", "timeout"))

    async def test_definitive_404_is_manual(self):
        it = item(self.url)
        self.start(it)
        self.discord.script = ["404"]
        state = await self.manager.deliver(self.session, it)
        self.assertEqual((state["status"], state["reason"], state["sent"]), ("manual", "http_404", 0))

    async def test_crash_while_in_flight_is_not_resent(self):
        it = item(self.url)
        self.start(it)
        state = self.store.load(SID)
        state.update(sent=2, thread_id="123456789012345679", inflight=2)
        self.store.save(state)
        self.assertEqual(self.store.recover(), 1)
        state = await self.manager.deliver(self.session, it)
        self.assertEqual((state["status"], state["reason"]), ("manual", "crash_inflight"))
        self.assertEqual(self.discord.calls, [])

    async def test_resume_from_portal_checkpoint(self):
        it = item(self.url, thread_id="123456789012345679", skip=2)
        self.start(it)
        state = await self.manager.deliver(self.session, it)
        self.assertEqual(state["status"], "delivered")
        self.assertEqual(len(self.discord.calls), 2)
        self.assertTrue(all(c["query"]["thread_id"] == "123456789012345679" for c in self.discord.calls))

    async def test_connection_refused_is_retried(self):
        it = item("http://127.0.0.1:9" + HOOK_PATH)
        self.start(it)
        self.manager.max_rate_wait = 60
        state = await self.manager.deliver(self.session, it)
        self.assertEqual((state["status"], state["reason"]), ("manual", "rate_limited"))
        self.assertEqual(state["sent"], 0)


class AcceptTests(unittest.TestCase):
    def test_validation_and_idempotent_accept(self):
        async def body():
            with tempfile.TemporaryDirectory() as d:
                m = rd.Manager(rd.DeliveryStore(d))
                good = item("https://discord.com" + HOOK_PATH)
                bad = [None, dict(good, id="x"), dict(good, kind="other"),
                       dict(good, webhook="https://evil.example/api/webhooks/1/2"),
                       dict(good, steps=[]), dict(good, skip=1), dict(good, thread_id="abc")]
                m.accept([good, good] + bad)
                self.assertEqual(m.queue.qsize(), 1)
                reports = m.take_reports()
                self.assertEqual({r["id"]: r["status"] for r in reports}, {SID: "working"})
                # Re-sent while active: no second queue entry.
                m.accept([good])
                self.assertEqual(m.queue.qsize(), 1)
                # Once final, the stored result is reported without any new work.
                st = m.store.load(SID)
                st.update(status="delivered", thread_id="123456789012345679", sent=4)
                m.store.save(st)
                m.active.clear()
                m.take_reports()
                m.accept([good])
                self.assertEqual(m.queue.qsize(), 1)
                self.assertTrue(m.has_final_reports())
                self.assertEqual(m.take_reports()[0]["status"], "delivered")
        asyncio.run(body())


class BridgeTests(unittest.IsolatedAsyncioTestCase):
    """The worker against a fake signed Apps Script doPost."""

    async def test_worker_round_trip(self):
        key = "c" * 64
        discord = FakeDiscord()
        drunner, hook = await serve(discord.handle, HOOK_PATH)
        requests = []
        event = {"id": "d" * 64, "uid": "123456789012345678", "username": "u", "at": int(time.time()),
                 "route": "appeal", "decision": "approved", "action": "view", "userAgent": "",
                 "language": "", "timezone": "", "browserId": ""}
        stale = dict(event, id="e" * 64, route="nonsense")

        async def dopost(request):
            data = await request.json()
            assert hmac.compare_digest(data["mac"], rosy_gate.sign(key, data["body"]))
            r = json.loads(data["body"])
            requests.append(r)
            reply = dict(nonce=r["nonce"], jobs=[], audits=[], deliveries=[])
            if len(requests) == 1:
                reply["audits"] = [event, stale]
            delivered = any(d["status"] == "delivered" for q in requests for d in q.get("deliveries") or [])
            if not delivered:
                reply["deliveries"] = [item(hook)]
            body = json.dumps(reply)
            return web.json_response(dict(body=body, mac=rosy_gate.sign(key, body)))

        arunner, url = await serve(dopost, "/exec")
        old_re = rd.WEBHOOK_RE
        rd.WEBHOOK_RE = re.compile(r"http://127\.0\.0\.1:[0-9]+/api/webhooks/[0-9]+/x+")
        tmp = tempfile.TemporaryDirectory()
        env = dict(DISCORD_BOT_TOKEN="t", ROSE_AUDIT_ENABLED="true", ROSE_AUDIT_DIR=tmp.name + "/sec",
                   ROSE_DELIVERY_DIR=tmp.name + "/del", ROSE_DELIVERY_ENABLED="true", ROSE_AUDIT_PROXY_KEY="", ROSE_ALT_WEBHOOK_URL="")
        saved = {k: os.environ.get(k) for k in env}
        os.environ.update(env)

        class Client:
            def is_closed(self):
                return any(d["status"] == "delivered" for q in requests for d in q.get("deliveries") or [])
        real_sleep = asyncio.sleep
        rosy_gate.asyncio.sleep = lambda d: real_sleep(min(d, 0.05))
        try:
            with self.assertLogs("rosy_gate", level="INFO") as logs:
                await asyncio.wait_for(rosy_gate.worker(Client(), url, key), 20)
        finally:
            rosy_gate.asyncio.sleep = real_sleep
            rd.WEBHOOK_RE = old_re
            for k, v in saved.items():
                if v is None:
                    os.environ.pop(k, None)
                else:
                    os.environ[k] = v
            await drunner.cleanup()
            await arunner.cleanup()
        # Both the good and the malformed audit event were acknowledged.
        acked = {a for q in requests for a in q["audit_ack"]}
        self.assertEqual(acked, {event["id"], stale["id"]})
        # Exactly one forum thread worth of messages despite the portal re-sending the id.
        self.assertEqual(len(discord.calls), 4)
        self.assertEqual(sum(1 for c in discord.calls if "thread_id" not in c["query"]), 1)
        final = [d for q in requests for d in q.get("deliveries") or [] if d["status"] == "delivered"]
        self.assertEqual(final[0]["id"], SID)
        self.assertEqual(len(final[0]["messages"]), 4)
        text = "\n".join(logs.output)
        self.assertIn("event type=1", text)
        self.assertNotIn("webhooks", text)
        self.assertNotIn(event["uid"], text)
        tmp.cleanup()


if __name__ == "__main__":
    logging.basicConfig(level=logging.WARNING)
    unittest.main()
