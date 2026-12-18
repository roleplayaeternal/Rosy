"""One-off preflight with the production listener and no persistent audit store."""
import asyncio, getpass, hashlib, hmac, ipaddress, logging, re, secrets, sys, time
from dotenv import dotenv_values
from rosy_security import start_ip_listener, InvalidEvent

class Probe:
    def __init__(self, expected):
        self.expected = expected
        self.nonce = secrets.token_hex(16)
        self.result = asyncio.get_running_loop().create_future()
        self.loop = asyncio.get_running_loop()

    def record(self, event, ip):
        if event.get('probe') != self.nonce or set(event) != {'probe','at'}:
            raise InvalidEvent('probe only')
        matched = ipaddress.ip_address(ip) == self.expected
        def finish():
            if not self.result.done():
                self.result.set_result(matched)
        self.loop.call_soon_threadsafe(finish)

async def main():
    if not sys.stdin.isatty():
        raise SystemExit('Use an interactive SSH terminal.')
    env = dotenv_values('.env')
    key, proxy, url = [env.get(k) or '' for k in ('ROSE_GATE_KEY','ROSE_AUDIT_PROXY_KEY','ROSE_GATE_URL')]
    proxy = getpass.getpass('Nginx proxy key (hidden): ').strip()
    if not all(re.fullmatch('[a-f0-9]{64}', k) for k in (key,proxy)) or not re.fullmatch(r'https://script\.google\.com/macros/s/[\w-]+/exec',url):
        raise SystemExit('Check local gate and proxy settings.')
    try:
        address = ipaddress.ip_address(getpass.getpass('Expected public IP of your browser (hidden): ').strip())
    except ValueError:
        raise SystemExit('Invalid address.') from None
    if not address.is_global:
        raise SystemExit('Use the public address of the testing network.')
    probe = Probe(address)
    runner = await start_ip_listener(probe,key,proxy,8791,bind='127.0.0.1')
    try:
        until = int(time.time()) + 600
        proof = hmac.new(key.encode(),f'rose-probe:{probe.nonce}:{until}'.encode(),hashlib.sha256).hexdigest()
        print('Open privately in your browser within 10 minutes and press Send test request:')
        print(f'{url}?resource=probe&nonce={probe.nonce}&until={until}&proof={proof}')
        matched = await asyncio.wait_for(probe.result,600)
        await asyncio.sleep(.3)
        print('PASS: signed request and address match.' if matched else 'FAIL: signed request but different address.')
        if matched and input('Save the verified settings to .env? Type YES: ').strip() == 'YES':
            from dotenv import set_key
            import os
            os.chmod('.env',0o600)
            for name,value in [('ROSE_AUDIT_PORT','8791'),('ROSE_AUDIT_BIND','127.0.0.1'),('ROSE_AUDIT_PROXY_KEY',proxy),('ROSE_AUDIT_ENABLED','true')]:
                set_key('.env',name,value,quote_mode='never')
            os.chmod('.env',0o600)
            print('Settings saved. Restart Rosy once.')
        return 0 if matched else 1
    except asyncio.TimeoutError:
        print('FAIL: no valid signed test received.')
        return 1
    finally:
        await runner.cleanup()

if __name__ == '__main__':
    logging.disable(logging.CRITICAL)
    raise SystemExit(asyncio.run(main()))
