"""File-backed security observations for Rosehaven's authenticated access portal."""
import hashlib
import hmac
import contextlib
import fcntl
import ipaddress
import json
import os
import re
import secrets
import tempfile
import threading
import time
from pathlib import Path

from aiohttp import web

ROUTES = {"policy", "handbook", "staff", "appeal"}
DECISIONS = {"approved", "denied", "unavailable"}
ID_RE = re.compile(r"[0-9a-f]{64}")
USER_RE = re.compile(r"[0-9]{15,20}")
BROWSER_RE = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}")
RECEIPT_TTL = 86400


class InvalidEvent(ValueError):
    pass


def bounded(value, maximum):
    return "".join(c for c in value[:maximum] if c.isprintable()) if isinstance(value, str) else ""


def atomic_json(path, data):
    fd, tmp = tempfile.mkstemp(prefix=".write-", dir=path.parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False, separators=(",", ":"))
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, path)
        # The tempfile and final file are both owner-readable only.
        os.chmod(path, 0o600)
        dirfd = os.open(path.parent, os.O_RDONLY)
        try:
            os.fsync(dirfd)
        finally:
            os.close(dirfd)
    finally:
        if os.path.exists(tmp):
            os.unlink(tmp)


def validate_event(event, now):
    if not isinstance(event, dict):
        raise InvalidEvent("event")
    if not isinstance(event.get("id"), str) or not isinstance(event.get("uid"), str) or not ID_RE.fullmatch(event["id"]) or not USER_RE.fullmatch(event["uid"]):
        raise InvalidEvent("identity")
    if any(not isinstance(event.get(k), str) for k in ("route", "decision", "action")) or event["route"] not in ROUTES or event["decision"] not in DECISIONS or event["action"] not in {"view", "submit"}:
        raise InvalidEvent("event type")
    at = event.get("at")
    if type(at) is not int or not now - RECEIPT_TTL < at <= now + 90:
        raise InvalidEvent("event time")
    return dict(id=event["id"], uid=event["uid"], at=at, route=event["route"],
                decision=event["decision"], action=event["action"],
                username=bounded(event.get("username"), 80))


class AuditStore:
    def __init__(self, directory, retention_days=None):
        self.directory = Path(directory)
        self.directory.mkdir(mode=0o700, parents=True, exist_ok=True)
        self.directory.chmod(0o700)
        self.file = self.directory / "account_profiles.json"
        self.key_path = self.directory / "identifier.key"
        self.alerts_enabled = False
        self.alert_work = threading.Event()
        self.alert_work.set()
        self.lock = threading.Lock()
        # None keeps security records until someone asks for removal (forget()).
        # Short-lived deduplication receipts are always cleared after a day.
        self.retention = None if not retention_days else max(1, int(retention_days)) * 86400
        self.lock_path = self.directory / ".state.lock"
        if self.file.exists() and not self.key_path.exists():
            raise ValueError("Security identifier key missing; restore it from backup")
        if not self.key_path.exists():
            with os.fdopen(
                os.open(self.key_path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600), "wb"
            ) as f:
                f.write(secrets.token_bytes(32))
                f.flush()
                os.fsync(f.fileno())
        self.key = self.key_path.read_bytes()
        if len(self.key) != 32:
            raise ValueError("Invalid security identifier key")
        self.key_path.chmod(0o600)
        if self.file.exists():
            self.file.chmod(0o600)
            self._load()

    def _load(self):
        if not self.file.exists():
            return {"version": 1, "profiles": {}, "flags": {}, "receipts": {}}
        with self.file.open(encoding="utf-8") as f:
            state = json.load(f)
        if state.get("version") != 1 or any(not isinstance(state.get(k), dict) for k in ("profiles", "flags", "receipts")):
            raise ValueError("Invalid security data; refusing to overwrite")
        return state

    def _hash(self, kind, value):
        return hmac.new(self.key, (kind + ":" + value).encode(), hashlib.sha256).hexdigest()

    @contextlib.contextmanager
    def _locked(self):
        """Thread lock plus a file lock, so the removal tool can run while Rosy runs."""
        with self.lock:
            fd = os.open(self.lock_path, os.O_CREAT | os.O_RDWR, 0o600)
            try:
                fcntl.flock(fd, fcntl.LOCK_EX)
                yield
            finally:
                os.close(fd)

    def _prune(self, state, now):
        state["receipts"] = {k: v for k, v in state["receipts"].items() if v["at"] > now - RECEIPT_TTL}
        if self.retention is None:
            return
        cutoff = now - self.retention
        for uid, profile in list(state["profiles"].items()):
            if profile["last_seen"] < cutoff:
                del state["profiles"][uid]
                continue
            for kind in ("ips", "browsers"):
                profile[kind] = {k: v for k, v in profile[kind].items() if v["last_seen"] >= cutoff}
        for flag_id, flag in list(state["flags"].items()):
            a, b = flag["accounts"]
            if flag["last_seen"] < cutoff or a not in state["profiles"] or b not in state["profiles"]:
                del state["flags"][flag_id]

    def prune(self, now=None):
        now = int(time.time()) if now is None else now
        with self._locked():
            if not self.file.exists():
                return
            state = self._load()
            before = json.dumps(state, sort_keys=True)
            self._prune(state, now)
            if json.dumps(state, sort_keys=True) != before:
                atomic_json(self.file, state)

    def record(self, event, *, ip=None, now=None):
        now = int(time.time()) if now is None else now
        e = validate_event(event, now)
        uid, eid, at = e["uid"], e["id"], e["at"]
        browser = event.get("browserId", "")
        signals = {}
        if isinstance(browser, str) and BROWSER_RE.fullmatch(browser):
            signals["browsers"] = self._hash("browser", browser)
        if ip is not None:
            parsed = ipaddress.ip_address(ip)
            if isinstance(parsed, ipaddress.IPv6Address) and parsed.ipv4_mapped:
                parsed = parsed.ipv4_mapped
            signals["ips"] = self._hash("ip", str(parsed))
        with self._locked():
            state = self._load()
            self._prune(state, now)
            profile = state["profiles"].setdefault(uid, {
                "username": "", "usernames": [], "first_seen": at, "last_seen": at,
                "total_visits": 0, "total_submissions": 0, "decisions": {}, "resources": {},
                "ips": {}, "browsers": {}, "last_browser_info": {}
            })
            existing = state["receipts"].get(eid)
            identity = [uid, e["route"], e["action"], e["decision"], at]
            # A ticket is one visit. The portal may rebuild the same ticket's event
            # later (cache eviction, page reload, duplicate RPC) with a newer "at".
            # That is a duplicate, not a conflict: only the who/what/decision matter.
            if existing and list(existing["identity"])[:4] != identity[:4]:
                raise InvalidEvent("conflicting receipt")
            receipt = existing or {"at": at, "identity": identity, "signals": {}}
            if not existing:
                counter = "total_visits" if e["action"] == "view" else "total_submissions"
                profile[counter] += 1
                route = profile["resources"].setdefault(e["route"], {"visits": 0, "submissions": 0, "decisions": {}})
                route["visits" if e["action"] == "view" else "submissions"] += 1
                for target in (profile["decisions"], route["decisions"]):
                    key = e["action"] + ":" + e["decision"]
                    target[key] = target.get(key, 0) + 1
                if e["decision"] in {"approved", "denied"}:
                    key = "last_ban_check" if e["route"] in {"appeal", "handbook"} else "last_member_check"
                    if at >= profile.get(key, {}).get("at", 0):
                        profile[key] = {"at": at, "eligible": e["decision"] == "approved"}
            if e["username"] and e["username"] not in profile["usernames"]:
                profile["usernames"].append(e["username"])
            if at >= profile["last_seen"] and e["username"]:
                profile["username"] = e["username"]
            profile["first_seen"] = min(profile["first_seen"], at)
            profile["last_seen"] = max(profile["last_seen"], at)
            info = {k: bounded(event.get(k), size) for k, size in (("userAgent", 300), ("language", 40), ("timezone", 80))}
            if any(info.values()) and at >= profile["last_browser_info"].get("at", 0):
                profile["last_browser_info"] = dict(info, at=at)
            # One observation per type per receipt. Retried or replayed requests
            # cannot inflate counts or attach additional IP/browser identifiers.
            for kind, digest in signals.items():
                if kind in receipt["signals"]:
                    continue
                receipt["signals"][kind] = digest
                entry = profile[kind].setdefault(digest, {"first_seen": at, "last_seen": at, "visits": 0, "submissions": 0})
                entry["first_seen"] = min(entry["first_seen"], at)
                entry["last_seen"] = max(entry["last_seen"], at)
                entry["visits" if e["action"] == "view" else "submissions"] += 1
                for other, candidate in state["profiles"].items():
                    if other == uid or digest not in candidate[kind]:
                        continue
                    accounts = sorted([uid, other])
                    flag_id = self._hash("flag", "|".join(accounts + [kind]))
                    if self.alerts_enabled and flag_id not in state["flags"]:
                        self.alert_work.set()
                    flag = state["flags"].setdefault(flag_id, {
                        "notify": self.alerts_enabled,
                        "accounts": accounts, "type": "shared_ip" if kind == "ips" else "shared_browser",
                        "first_seen": at, "last_seen": at, "occurrences": 0, "status": "review"
                    })
                    flag["first_seen"] = min(flag["first_seen"], at)
                    flag["last_seen"] = max(flag["last_seen"], at)
                    flag["occurrences"] += 1
            state["receipts"][eid] = receipt
            atomic_json(self.file, state)
        return eid


    def pending_alert(self):
        with self._locked():
            state = self._load()
            self._prune(state, int(time.time()))
            pair, selected = None, {}
            for key, flag in state["flags"].items():
                if flag.get("notify") is not True or flag.get("status") != "review":
                    continue
                if flag["type"] not in ("shared_browser", "shared_ip"):
                    continue
                ids = tuple(flag["accounts"])
                if len(ids) != 2 or not all(USER_RE.fullmatch(uid) for uid in ids):
                    continue
                if pair is None:
                    pair = ids
                if ids == pair:
                    selected[key] = flag["type"]
            if not selected:
                self.alert_work.clear()
                return None
            return pair, selected

    def finish_alert(self, selected):
        with self._locked():
            state = self._load()
            for key in selected:
                if key in state["flags"]:
                    state["flags"][key]["notify"] = False
            atomic_json(self.file, state)


    def lookup(self, uid):
        """Summary of what is stored for one Discord ID (counts only, no hashes)."""
        if not USER_RE.fullmatch(uid):
            raise ValueError("Discord ID must be 15-20 digits")
        with self._locked():
            state = self._load()
            profile = state["profiles"].get(uid)
            return dict(
                profile=profile is not None,
                usernames=list(profile["usernames"]) if profile else [],
                first_seen=profile["first_seen"] if profile else None,
                last_seen=profile["last_seen"] if profile else None,
                visits=profile["total_visits"] if profile else 0,
                submissions=profile["total_submissions"] if profile else 0,
                flags=sum(1 for f in state["flags"].values() if uid in f["accounts"]),
                receipts=sum(1 for r in state["receipts"].values() if r["identity"][0] == uid),
            )

    def forget(self, uid):
        """Remove every security record for one Discord ID: its profile (usernames,
        counters, hashed network and browser identifiers, browser details), every
        potential-alt flag that names it, and its pending deduplication receipts."""
        if not USER_RE.fullmatch(uid):
            raise ValueError("Discord ID must be 15-20 digits")
        with self._locked():
            state = self._load()
            removed = dict(
                profile=state["profiles"].pop(uid, None) is not None,
                flags=0, receipts=0)
            for key in [k for k, f in state["flags"].items() if uid in f["accounts"]]:
                del state["flags"][key]
                removed["flags"] += 1
            for key in [k for k, r in state["receipts"].items() if r["identity"][0] == uid]:
                del state["receipts"][key]
                removed["receipts"] += 1
            if any(removed.values()):
                atomic_json(self.file, state)
            return removed


def proxy_ip(request, proxy_key):
    # Only the configured, authenticated HTTPS reverse proxy may assert an IP.
    # It must strip/overwrite the corresponding incoming headers.
    supplied = request.headers.get("X-Rosehaven-Proxy-Key", "")
    if not hmac.compare_digest(supplied, proxy_key):
        raise ValueError("untrusted proxy")
    ip = request.headers.get("X-Rosehaven-Client-IP", "")
    parsed = ipaddress.ip_address(ip)
    return str(parsed)


def verified_receipt(payload, gate_key, now):
    body, mac = payload["body"], payload["mac"]
    if not isinstance(body, str) or len(body) > 4096 or not isinstance(mac, str):
        raise ValueError("receipt")
    expected = hmac.new(gate_key.encode(), ("rose-audit-v1:" + body).encode(), hashlib.sha256).hexdigest()
    if not hmac.compare_digest(mac, expected):
        raise ValueError("receipt signature")
    event = json.loads(body)
    if type(event.get("at")) is not int or not now - 180 < event["at"] <= now + 30:
        raise ValueError("receipt expired")
    return event


async def start_ip_listener(store, gate_key, proxy_key, port, bind="127.0.0.1"):
    import asyncio
    async def visit(request):
        try:
            ip = proxy_ip(request, proxy_key)
            if request.content_type != "text/plain":
                raise ValueError("content type")
            payload = json.loads(await request.text())
            event = verified_receipt(payload, gate_key, int(time.time()))
        except (ValueError, KeyError, TypeError):
            return web.Response(status=403, headers={"Cache-Control": "no-store"})
        except web.HTTPRequestEntityTooLarge:
            return web.Response(status=413)
        try:
            await asyncio.to_thread(store.record, event, ip=ip)
            return web.Response(status=204, headers={"Cache-Control": "no-store"})
        except InvalidEvent:
            return web.Response(status=403, headers={"Cache-Control": "no-store"})
        except Exception:
            return web.Response(status=503, headers={"Cache-Control": "no-store"})
    app = web.Application(client_max_size=8192)
    app.router.add_post("/rosehaven/visit", visit)
    runner = web.AppRunner(app, access_log=None)
    await runner.setup()
    try:
        await web.TCPSite(runner, bind, port).start()
    except BaseException:
        await runner.cleanup()
        raise
    return runner
