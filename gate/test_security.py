import asyncio
import hashlib
import hmac
import json
import os
import tempfile
import time
import unittest
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from rosy_security import AuditStore, verified_receipt, proxy_ip, InvalidEvent, start_ip_listener
from aiohttp import ClientSession


def event(id, uid="123456789012345678", **kw):
    return dict(id=id * 64, uid=uid, username="user", at=int(time.time()),
                route="policy", decision="approved", action="view",
                browserId="d7452f37-8436-4bee-81ca-27c3ee88370c", **kw)


def signed(e, key):
    body = json.dumps(e, separators=(",", ":"))
    return {"body": body, "mac": hmac.new(key.encode(), ("rose-audit-v1:" + body).encode(), hashlib.sha256).hexdigest()}


class AuditTests(unittest.TestCase):
    def test_unique_counts_and_hashes(self):
        with tempfile.TemporaryDirectory() as d:
            store = AuditStore(d)
            a = event("a")
            store.record(a)
            store.record(a, ip="192.0.2.1")
            store.record(a, ip="192.0.2.2")
            b = event("b")
            store.record(b, ip="::ffff:192.0.2.1")
            c = event("c", "234567890123456789")
            store.record(c, ip="192.0.2.1")
            store.record(c, ip="192.0.2.1")
            state = json.loads(store.file.read_text())
            p = state["profiles"][a["uid"]]
            self.assertEqual(p["total_visits"], 2)
            self.assertEqual(p["resources"]["policy"]["visits"], 2)
            self.assertEqual(len(p["ips"]), 1)
            self.assertEqual(next(iter(p["ips"].values()))["visits"], 2)
            self.assertEqual(len(p["browsers"]), 1)
            self.assertEqual(len(state["flags"]), 2)
            self.assertTrue(all(f["occurrences"] == 1 for f in state["flags"].values()))
            raw = store.file.read_text()
            self.assertNotIn("192.0.2.1", raw)
            self.assertNotIn(a["browserId"], raw)
            self.assertEqual(store.file.stat().st_mode & 0o777, 0o600)
            self.assertEqual(store.key_path.stat().st_mode & 0o777, 0o600)
            reopened = AuditStore(d)
            reopened.record(a)
            self.assertEqual(json.loads(reopened.file.read_text())["profiles"][a["uid"]]["total_visits"], 2)
            with self.assertRaises(InvalidEvent):
                reopened.record(dict(a, decision="denied"))
            # By default nothing but day-old dedup receipts is ever removed automatically.
            reopened.prune(now=a["at"] + 400 * 86400)
            state = json.loads(reopened.file.read_text())
            self.assertIn(a["uid"], state["profiles"])
            self.assertEqual(len(state["flags"]), 2)
            self.assertEqual(state["receipts"], {})
            # An explicit retention period still works if ever configured.
            reopened = AuditStore(d, retention_days=90)
            reopened.prune(now=a["at"] + 91 * 86400)
            state = json.loads(reopened.file.read_text())
            self.assertEqual(state["profiles"], {})
            self.assertEqual(state["flags"], {})
            self.assertEqual(state["receipts"], {})

    def test_rebuilt_portal_event_is_a_duplicate_not_a_conflict(self):
        # The portal can rebuild a ticket's event later with a newer "at" when its
        # short-lived dedup cache entry is evicted. That must be acknowledged as a
        # duplicate, not rejected as malformed, and must not inflate counts.
        with tempfile.TemporaryDirectory() as d:
            store = AuditStore(d)
            a = event("a")
            store.record(a)
            self.assertEqual(store.record(dict(a, at=a["at"] + 700), now=a["at"] + 700), a["id"])
            p = json.loads(store.file.read_text())["profiles"][a["uid"]]
            self.assertEqual(p["total_visits"], 1)
            self.assertEqual(p["last_seen"], a["at"] + 700)
            for change in (dict(decision="denied"), dict(action="submit"), dict(route="staff"),
                           dict(uid="234567890123456789")):
                with self.assertRaises(InvalidEvent):
                    store.record(dict(a, **change))

    def test_apps_script_event_shape(self):
        # Exactly the fields PrivateDocument.gs auditAccess_ sends, including the
        # empty browserId and blank browser details it uses when they are missing.
        now = int(time.time())
        for route in ("policy", "handbook", "staff", "appeal"):
            for decision in ("approved", "denied", "unavailable"):
                for action in ("view", "submit"):
                    with tempfile.TemporaryDirectory() as d:
                        e = {"id": "0123456789abcdef" * 4, "uid": "1234567890123456789",
                             "username": "rosé ✿ user", "at": now, "route": route,
                             "decision": decision, "action": action, "userAgent": "",
                             "language": "", "timezone": "", "browserId": ""}
                        self.assertEqual(AuditStore(d).record(e, now=now), e["id"])

    def test_forget_removes_one_account_only(self):
        with tempfile.TemporaryDirectory() as d:
            store = AuditStore(d)
            a, b = event("a"), event("b", "234567890123456789")
            c = dict(event("c", "345678901234567890"), browserId="aaaaaaaa-8436-4bee-81ca-27c3ee88370c")
            for e in (a, b, c):
                store.record(e, ip="192.0.2.1")
            self.assertEqual(store.lookup(a["uid"])["flags"], 3)  # ip with b, c; browser with b
            removed = store.forget(a["uid"])
            self.assertEqual(removed, dict(profile=True, flags=3, receipts=1))
            state = json.loads(store.file.read_text())
            self.assertNotIn(a["uid"], state["profiles"])
            self.assertNotIn(a["uid"], store.file.read_text())
            self.assertTrue(all(a["uid"] not in f["accounts"] for f in state["flags"].values()))
            self.assertEqual(set(state["profiles"]), {b["uid"], c["uid"]})
            self.assertEqual(len(state["flags"]), 1)  # b<->c shared IP survives
            self.assertEqual(store.forget(a["uid"]), dict(profile=False, flags=0, receipts=0))
            with self.assertRaises(ValueError):
                store.forget("not-an-id")

    def test_forget_from_another_process_while_rosy_writes(self):
        import subprocess
        with tempfile.TemporaryDirectory() as d:
            store = AuditStore(d)
            uid = "123456789012345678"
            store.record(event("a", uid))
            root = Path(__file__).resolve().parents[1]
            env = dict(os.environ, ROSE_AUDIT_DIR=d)
            proc = subprocess.Popen([sys.executable, str(root / "rose_forget.py"), uid, "--yes"],
                                    cwd=root, env=env, stdout=subprocess.PIPE, text=True)
            for i in range(30):
                store.record(dict(event("a", "2345678901234567%02d" % i), id=format(i + 1, "064x")))
            out = proc.communicate(timeout=30)[0]
            self.assertEqual(proc.returncode, 0, out)
            self.assertIn("profile=yes", out)
            state = json.loads(store.file.read_text())
            self.assertNotIn(uid, state["profiles"])
            self.assertEqual(len(state["profiles"]), 30)

    def test_corruption_is_not_overwritten(self):
        with tempfile.TemporaryDirectory() as d:
            store = AuditStore(d)
            store.record(event("a"))
            store.file.write_text("corrupt")
            with self.assertRaises(json.JSONDecodeError):
                store.record(event("b"))
            self.assertEqual(store.file.read_text(), "corrupt")

    def test_receipt(self):
        e = event("a")
        data = signed(e, "a"*64)
        self.assertEqual(verified_receipt(data, "a"*64, e["at"]), e)
        with self.assertRaises(ValueError):
            verified_receipt(data, "b"*64, e["at"])
        with self.assertRaises(ValueError):
            verified_receipt(data, "a"*64, e["at"]+181)


class EndpointTests(unittest.IsolatedAsyncioTestCase):
    async def test_proxy_and_replay(self):
        with tempfile.TemporaryDirectory() as d:
            store = AuditStore(d)
            key, proxy = "a"*64, "b"*64
            runner = await start_ip_listener(store, key, proxy, 0)
            self.assertEqual(runner.addresses[0][0], "127.0.0.1")
            port = runner.addresses[0][1]
            e = event("d")
            uri = f"http://127.0.0.1:{port}/rosehaven/visit"
            payload = json.dumps(signed(e,key))
            try:
                async with ClientSession() as session:
                    async with session.post(uri, data=payload,headers={"X-Rosehaven-Client-IP":"192.0.2.4"}) as r:
                        self.assertEqual(r.status,403)
                    headers={"X-Rosehaven-Client-IP":"192.0.2.4","X-Rosehaven-Proxy-Key":proxy}
                    for i in range(2):
                        async with session.post(uri,data=payload,headers=headers) as r:
                            self.assertEqual(r.status,204)
                p=json.loads(store.file.read_text())["profiles"][e["uid"]]
                self.assertEqual(p["total_visits"],1)
                self.assertEqual(next(iter(p["ips"].values()))["visits"],1)
            finally:
                await runner.cleanup()


if __name__ == "__main__":
    unittest.main()
