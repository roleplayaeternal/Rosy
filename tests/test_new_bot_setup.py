from pathlib import Path
import shutil
import subprocess
import sys

from dotenv import dotenv_values

ROOT = Path(__file__).resolve().parents[1]
EXPECTED_USERS = '1196364781297348732,101444219532513280'


def test_new_bot_template_is_safe_and_allowlisted():
    values = dotenv_values(ROOT / '.env.example')
    assert values['DISCORD_GUILD_ID'] == '716097476754407476'
    assert values['DISCORD_ALLOWED_USER_IDS'] == EXPECTED_USERS
    assert values['DISCORD_BOT_TOKEN'] == ''
    assert values['AMITY_ENABLED'] == 'false'
    assert values['DRY_RUN'] == 'true'


def test_migration_keeps_new_bot_identity_and_operator_allowlist(tmp_path):
    target = tmp_path / '.env'
    shutil.copy(ROOT / '.env.example', target)
    fake_legacy = tmp_path / 'legacy.env'
    fake_legacy.write_text(
        'DISCORD_TOKEN=old_bot_token\n'
        'DISCORD_ALLOWED_USER_IDS=999999999999999999\n'
        'DRY_RUN=false\n'
        'X_API_KEY=dummy_migrated_key\n'
        'DISCORD_QOTD_WEBHOOK_URL=https://discord.example.invalid/webhook\n',
        encoding='utf-8',
    )
    result = subprocess.run(
        [sys.executable, str(ROOT / 'scripts' / 'import_amity_env.py'), str(fake_legacy), '--target', str(target)],
        capture_output=True, text=True, check=True,
    )
    assert 'dummy_migrated_key' not in result.stdout
    values = dotenv_values(target)
    assert values['DISCORD_BOT_TOKEN'] == ''
    assert values['DISCORD_ALLOWED_USER_IDS'] == EXPECTED_USERS
    assert values['DRY_RUN'] == 'true'
    assert values['AMITY_ENABLED'] == 'false'
    assert values['X_API_KEY'] == 'dummy_migrated_key'
