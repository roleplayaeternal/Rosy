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


async def exchange(session, url, key, results, audit_ack=()):
    nonce = secrets.token_hex(16)
    body = json.dumps(dict(time=int(time.time()), nonce=nonce, results=results, audit_ack=list(audit_ack)))
    async with session.post(url, json=dict(body=body, mac=sign(key, body))) as response:
        response.raise_for_status()
        data = await response.json(content_type=None)
    if not hmac.compare_digest(sign(key, data['body']), data['mac']):
        raise ValueError('signature')
    batch = json.loads(data['body'])
    if batch['nonce'] != nonce:
        raise ValueError('nonce')
    return batch['jobs'], batch.get('audits', [])


async def worker(client, url, key):
    import rosy_security as security
    from pathlib import Path

    token = os.getenv("DISCORD_BOT_TOKEN", "").strip()
    if not token:
        log.error("Rosehaven access worker missing bot token")
        return
    results, ack = [], []
    store, runner = None, None
    last_prune = 0
    connected = False
    if os.getenv("ROSE_AUDIT_ENABLED", "").lower() == "true":
        try:
            store = security.AuditStore(
                Path(os.getenv("ROSE_AUDIT_DIR", str(Path(__file__).resolve().parent / "rosehaven_security"))),
                retention_days=int(os.getenv("ROSE_AUDIT_RETENTION_DAYS", "90")),
            )
            log.info("Rosehaven file-backed access audit enabled")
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
    try:
        async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=20)) as session:
            while not client.is_closed():
                try:
                    submitted = len(results)
                    jobs, audits = await exchange(session, url, key, results, ack)
                    if not connected:
                        log.info("Rosehaven access bridge connected (direct Discord ID lookup)")
                        connected = True
                    if submitted:
                        log.info("Rosehaven verification responses submitted: %d", submitted)
                    results, ack = [], []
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
                                log.warning("Rejected malformed Rosehaven audit event (%s)", type(exc).__name__)
                                if isinstance(event, dict) and isinstance(event.get("id"), str):
                                    ack.append(event["id"])
                            except Exception as exc:
                                log.warning("Rosehaven audit write failed (%s); will retry", type(exc).__name__)
                        if time.monotonic() - last_prune >= 3600:
                            try:
                                await asyncio.to_thread(store.prune)
                                last_prune = time.monotonic()
                            except Exception as exc:
                                log.warning("Rosehaven audit retention check failed (%s)", type(exc).__name__)
                    if results or ack:
                        continue
                except Exception as exc:
                    log.warning("Rosehaven bridge unavailable (%s)", type(exc).__name__)
                await asyncio.sleep(5)
    finally:
        if runner is not None:
            await runner.cleanup()


def start(client):
    url = os.getenv('ROSE_GATE_URL', '')
    key = os.getenv('ROSE_GATE_KEY', '')
    if not url and not key:
        return None
    if not re.fullmatch(r'https://script\.google\.com/macros/s/[\w-]+/exec', url) or not re.fullmatch('[0-9a-f]{64}', key):
        log.error('Rosehaven bridge disabled. Check ROSE_GATE_URL and ROSE_GATE_KEY.')
        return None
    log.info('Starting Rosehaven access checks')
    return asyncio.create_task(worker(client, url, key))
