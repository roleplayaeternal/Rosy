"""Outbound-only bridge. No Discord credentials leave the bot."""
import asyncio
import hashlib
import hmac
import json
import logging
import os
import re
import secrets
import time

import aiohttp

log = logging.getLogger(__name__)
GUILD = 716097476754407476


async def check(guild, job):
    import discord
    uid = job['uid']
    if not re.fullmatch(r'[0-9]{15,20}', uid):
        return False
    try:
        user = discord.Object(id=int(uid))
        if job['rule'] == 'ban':
            return (await guild.fetch_ban(user)).user.id == user.id
        if job['rule'] == 'member':
            m = await guild.fetch_member(user.id)
            return m.id == user.id and not m.bot and not m.pending
    except discord.NotFound:
        return False
    return False


async def check_rest(session, token, job):
    """Query exactly one Discord user, independent of gateway member caches."""
    uid, rule = job.get('uid'), job.get('rule')
    if not isinstance(uid, str) or not re.fullmatch(r'[0-9]{15,20}', uid):
        return False
    if rule not in ('ban', 'member'):
        return False
    if not token:
        return None
    endpoint = 'bans' if rule == 'ban' else 'members'
    url = f'https://discord.com/api/v10/guilds/{GUILD}/{endpoint}/{uid}'
    async with session.get(url, headers={'Authorization': f'Bot {token}'},
                           allow_redirects=False) as response:
        if response.status == 404:
            return False
        if response.status != 200:
            log.warning('Rosehaven Discord lookup returned HTTP %s', response.status)
            return None
        data = await response.json()
        user = data.get('user') or {}
        return user.get('id') == uid and (rule == 'ban' or
                                          not user.get('bot') and not data.get('pending'))


def sign(key, body):
    return hmac.new(key.encode(), body.encode(), hashlib.sha256).hexdigest()


async def exchange(session, url, key, results, audit_ack=(), deliveries=None):
    nonce = secrets.token_hex(16)
    request = dict(time=int(time.time()), nonce=nonce, results=results, audit_ack=list(audit_ack))
    if deliveries is not None:
        request['deliveries'] = deliveries
    body = json.dumps(request)
    async with session.post(url, json=dict(body=body, mac=sign(key, body))) as response:
        response.raise_for_status()
        data = await response.json(content_type=None)
    if not hmac.compare_digest(sign(key, data['body']), data['mac']):
        raise ValueError('signature')
    batch = json.loads(data['body'])
    if batch['nonce'] != nonce:
        raise ValueError('nonce')
    return batch['jobs'], batch.get('audits', []), batch.get('deliveries', [])


async def worker(client, url, key):
    import rosy_security as security
    from pathlib import Path

    token = os.getenv("DISCORD_BOT_TOKEN", "").strip()
    if not token:
        log.error("Rosehaven access worker missing bot token")
        return
    results, ack = [], []
    store, runner = None, None
    alerts = None
    delivery, delivery_task = None, None
    last_prune = 0
    rejected, rejected_logged = {}, float("-inf")
    connected = False
    if os.getenv("ROSE_AUDIT_ENABLED", "").lower() == "true":
        try:
            store = security.AuditStore(
                Path(os.getenv("ROSE_AUDIT_DIR", str(Path(__file__).resolve().parent / "rosehaven_security"))),
                retention_days=int(os.getenv("ROSE_AUDIT_RETENTION_DAYS", "90")),
            )
            log.info("Rosehaven file-backed access audit enabled")
            hook = os.getenv("ROSE_ALT_WEBHOOK_URL", "").strip()
            if hook:
                if re.fullmatch(r"https://discord\.com/api/webhooks/[0-9]{15,20}/[A-Za-z0-9._-]{30,200}", hook):
                    store.alerts_enabled = True
                    alerts = asyncio.create_task(alert_worker(store, hook))
                    log.info("Rosehaven potential alt alerts enabled")
                else:
                    log.error("Invalid ROSE_ALT_WEBHOOK_URL; notifications disabled")
            proxy_key = os.getenv("ROSE_AUDIT_PROXY_KEY", "")
            if proxy_key:
                if not re.fullmatch("[0-9a-f]{64}", proxy_key):
                    raise ValueError("invalid proxy secret")
                bind = os.getenv("ROSE_AUDIT_BIND", "127.0.0.1")
                if bind not in {"127.0.0.1", "0.0.0.0"}:
                    raise ValueError("invalid IP listener bind")
                port = int(os.getenv("ROSE_AUDIT_PORT", "8791"))
                if not 1024 <= port <= 65535:
                    raise ValueError("invalid audit port")
                runner = await security.start_ip_listener(store, key, proxy_key, port, bind=bind)
                log.info("Rosehaven IP receipt listener started on port %d", port)
        except Exception as exc:
            log.error("Rosehaven audit setup failed (%s); membership checks remain available", type(exc).__name__)
    # Off by default: the portal (Apps Script) delivers to Discord itself.
    if os.getenv("ROSE_DELIVERY_ENABLED", "false").lower() == "true":
        try:
            import rosy_delivery
            delivery = rosy_delivery.Manager(rosy_delivery.DeliveryStore(Path(os.getenv(
                "ROSE_DELIVERY_DIR", str(Path(__file__).resolve().parent / "rosehaven_delivery")))))
            delivery_task = asyncio.create_task(delivery.run())
            log.info("Rosehaven Discord delivery handoff enabled")
        except Exception as exc:
            delivery = None
            log.error("Rosehaven delivery setup failed (%s); the portal keeps delivering itself", type(exc).__name__)
    try:
        async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=20)) as session:
            while not client.is_closed():
                try:
                    submitted = len(results)
                    reports = delivery.take_reports() if delivery is not None else None
                    try:
                        jobs, audits, handoffs = await exchange(session, url, key, results, ack, reports)
                    except BaseException:
                        if reports:
                            delivery.restore_reports(reports)
                        raise
                    if not connected:
                        log.info("Rosehaven access bridge connected (direct Discord ID lookup)")
                        connected = True
                    if submitted:
                        log.info("Rosehaven verification responses submitted: %d", submitted)
                    results, ack = [], []
                    if delivery is not None and handoffs:
                        delivery.accept(handoffs)
                    if jobs:
                        log.info("Rosehaven verification requests: %d", len(jobs))
                    for job in jobs[:8]:
                        try:
                            allowed = await check_rest(session, token, job)
                            log.info("Rosehaven verification: %s", "approved" if allowed is True else "denied" if allowed is False else "unavailable")
                        except Exception as exc:
                            log.warning("Rosehaven check failed (%s)", type(exc).__name__)
                            allowed = None
                        results.append(dict(id=job['id'], allow=allowed))
                    if store is not None:
                        for event in audits[:16]:
                            try:
                                receipt = await asyncio.to_thread(store.record, event)
                                ack.append(receipt)
                            except security.InvalidEvent as exc:
                                # A malformed event must never block the real access checks.
                                # Acknowledge it so the portal drops it, and log the reason
                                # (a fixed word, never event contents) once per minute.
                                reason = exc.args[0] if exc.args else "invalid"
                                rejected[reason] = rejected.get(reason, 0) + 1
                                if isinstance(event, dict) and isinstance(event.get("id"), str):
                                    ack.append(event["id"])
                            except Exception as exc:
                                log.warning("Rosehaven audit write failed (%s); will retry", type(exc).__name__)
                        if rejected and time.monotonic() - rejected_logged >= 60:
                            log.warning("Rejected Rosehaven audit events (acknowledged): %s",
                                        ", ".join("%s=%d" % kv for kv in sorted(rejected.items())))
                            rejected, rejected_logged = {}, time.monotonic()
                        if time.monotonic() - last_prune >= 3600:
                            try:
                                await asyncio.to_thread(store.prune)
                                last_prune = time.monotonic()
                            except Exception as exc:
                                log.warning("Rosehaven audit retention check failed (%s)", type(exc).__name__)
                    if results or ack or (delivery is not None and delivery.has_final_reports()):
                        continue
                except Exception as exc:
                    log.warning("Rosehaven bridge unavailable (%s)", type(exc).__name__)
                await asyncio.sleep(5)
    finally:
        if delivery_task is not None:
            delivery_task.cancel()
            await asyncio.gather(delivery_task, return_exceptions=True)
        if alerts is not None:
            alerts.cancel()
            await asyncio.gather(alerts, return_exceptions=True)
        if runner is not None:
            await runner.cleanup()


def start(client):
    url = os.getenv('ROSE_GATE_URL', '')
    key = os.getenv('ROSE_GATE_KEY', '')
    if not url and not key:
        log.warning('Rosehaven access checks are OFF: ROSE_GATE_URL and ROSE_GATE_KEY are not set')
        return None
    if not re.fullmatch(r'https://script\.google\.com/macros/s/[\w-]+/exec', url) or not re.fullmatch('[0-9a-f]{64}', key):
        log.error('Rosehaven bridge disabled. Check ROSE_GATE_URL and ROSE_GATE_KEY.')
        return None
    log.info('Starting Rosehaven access checks')
    task = asyncio.create_task(worker(client, url, key))

    def stopped(t):
        if not t.cancelled() and t.exception() is not None:
            log.error('Rosehaven access worker stopped (%s); restart Rosy', type(t.exception()).__name__)
    task.add_done_callback(stopped)
    return task

async def deliver_alert(store, session, hook):
    pending = await asyncio.to_thread(store.pending_alert)
    if not pending:
        return 0
    (a, b), selected = pending
    reasons = {"shared_ip": "Shared public IP", "shared_browser": "Shared portal browser identifier"}
    signals = " and ".join(reasons[k] for k in reasons if k in selected.values())
    payload = {
        "allowed_mentions": {"parse": []},
        "embeds": [{
            "title": "🌹 Potential alternate account",
            "color": 0xB54A70,
            "fields": [
                {"name": "Account 1", "value": f"<@{a}>\n`{a}`", "inline": True},
                {"name": "Account 2", "value": f"<@{b}>\n`{b}`", "inline": True},
                {"name": "Shared signal", "value": signals, "inline": False},
            ],
            "footer": {"text": "Review only. Shared networks or devices can link different people."},
        }],
    }
    async with session.post(hook, params={"wait": "true"}, json=payload,
                            allow_redirects=False) as response:
        if response.status == 429:
            return max(5, float((await response.json()).get("retry_after", 10)))
        if response.status != 200 or not (await response.json()).get("id"):
            log.warning("Rosehaven alert delivery failed (HTTP %d)", response.status)
            return 600 if response.status in (400, 401, 403, 404) else 60
    await asyncio.to_thread(store.finish_alert, selected)
    log.info("Rosehaven potential alt alert delivered")
    return 3


async def alert_worker(store, hook):
    async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=15)) as session:
        while True:
            await asyncio.sleep(3)
            while store.alert_work.is_set():
                try:
                    delay = await deliver_alert(store, session, hook)
                except Exception as exc:
                    # HTTP exception messages may contain the webhook secret.
                    log.warning("Rosehaven notification delayed (%s)", type(exc).__name__)
                    delay = 60
                if delay:
                    await asyncio.sleep(delay)
