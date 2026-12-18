import asyncio
import json
import tempfile
from test_security import AuditStore, event
from rosy_gate import deliver_alert


class MockDiscord:
    status = 429
    calls = 0

    def post(self, url, **opts):
        assert not opts["allow_redirects"]
        assert opts["json"]["allowed_mentions"] == {"parse": []}
        self.calls += 1
        self.body = json.dumps(opts["json"])
        embed = opts["json"]["embeds"][0]
        # Real line breaks only; a literal backslash-n used to show in Discord.
        assert not any("\\n" in f["value"] for f in embed["fields"]), embed
        assert [f["name"] for f in embed["fields"]] == ["Account 1", "Account 2", "Shared signal"]
        return self

    async def __aenter__(self):
        return self

    async def __aexit__(self, *args):
        pass

    async def json(self):
        return {"retry_after": 12} if self.status == 429 else {"id": "ok"}


async def test():
    with tempfile.TemporaryDirectory() as folder:
        store = AuditStore(folder)
        store.alerts_enabled = True
        ip = "192.0.2.15"
        store.record(event("a"), ip=ip)
        assert not store.pending_alert()
        other = event("b", "222222222222222222")
        store.record(other, ip=ip)
        assert store.alert_work.is_set()
        session = MockDiscord()
        assert await deliver_alert(store, session, "mock") == 12
        assert ip not in session.body and other["browserId"] not in session.body
        assert "Shared public IP" in session.body and "Shared portal browser" in session.body
        store = AuditStore(folder)
        store.alerts_enabled = True
        session.status = 200
        await deliver_alert(store, session, "mock")
        store.record(other, ip=ip)
        store.record(event("c"), ip=ip)
        assert not store.pending_alert()
        assert session.calls == 2
        print("Combined match, redaction, retry, restart and deduplication passed")


if __name__ == "__main__":
    asyncio.run(test())
