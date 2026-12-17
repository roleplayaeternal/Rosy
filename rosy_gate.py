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


def sign(key, body):
    return hmac.new(key.encode(), body.encode(), hashlib.sha256).hexdigest()


async def exchange(session, url, key, results):
    nonce = secrets.token_hex(16)
    body = json.dumps(dict(time=int(time.time()), nonce=nonce, results=results))
    async with session.post(url, json=dict(body=body, mac=sign(key, body))) as response:
        response.raise_for_status()
        data = await response.json(content_type=None)
    if not hmac.compare_digest(sign(key, data['body']), data['mac']):
        raise ValueError('signature')
    batch = json.loads(data['body'])
    if batch['nonce'] != nonce:
        raise ValueError('nonce')
    return batch['jobs']


async def worker(client, url, key):
    await client.wait_until_ready()
    results = []
    async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=20)) as session:
        while not client.is_closed():
            try:
                guild = client.get_guild(GUILD)
                if guild is None or not client.is_ready():
                    raise RuntimeError('guild unavailable')
                jobs = await exchange(session, url, key, results)
                results = []
                for job in jobs[:8]:
                    try:
                        allowed = await check(guild, job)
                    except Exception as exc:
                        log.warning("Rosehaven check failed (%s)", type(exc).__name__)
                        allowed = None
                    results.append(dict(id=job['id'], allow=allowed))
                if results:
                    continue
            except Exception as exc:
                log.warning("Rosehaven bridge unavailable (%s)", type(exc).__name__)
            await asyncio.sleep(15)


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
