#!/usr/bin/env python3
"""Put a secret into instance/config.json without it appearing anywhere.

    venv/bin/python scripts/set_secret.py STRIPE_LIVE_SECRET_KEY
    venv/bin/python scripts/set_secret.py STRIPE_LIVE_WEBHOOK_SECRET

It asks for the value with the keyboard echo off: paste it and press Enter.
The value is never shown, never lands in the shell history and never has to
be typed into the file by hand. Every other setting in the file is left alone.

The running site reads the Stripe secrets again by itself; any other secret
needs a restart to take effect. Stripe's test keys have their own names,
STRIPE_TEST_SECRET_KEY and STRIPE_TEST_WEBHOOK_SECRET, so both can be kept.
"""
import getpass
import json
import os
import shutil
import sys
import tempfile

HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
CONFIG = os.path.join(HERE, 'instance', 'config.json')

# What a value must start with, so a secret pasted under the wrong name is
# caught before it replaces a working one.
STARTS = {
    'STRIPE_LIVE_SECRET_KEY': ('sk_live_', 'rk_live_'),
    'STRIPE_LIVE_WEBHOOK_SECRET': ('whsec_',),
    'STRIPE_TEST_SECRET_KEY': ('sk_test_', 'rk_test_'),
    'STRIPE_TEST_WEBHOOK_SECRET': ('whsec_',),
    # For the card form in the phone app. Not secret, but one side's under the other's name wouldn't work.
    'STRIPE_LIVE_PUBLISHABLE_KEY': ('pk_live_',),
    'STRIPE_TEST_PUBLISHABLE_KEY': ('pk_test_',),
    'STRIPE_SECRET_KEY': ('sk_live_', 'sk_test_', 'rk_live_', 'rk_test_'),
    'STRIPE_WEBHOOK_SECRET': ('whsec_',),
}
# Settings for the phone app (garagesystem/apple.py). None is a secret in
# itself, but they go in the same file; the key's .p8 file is put on the
# server by hand and only its path is given here.
APPLE = ('APPLE_BUNDLE_ID', 'APPLE_ISSUER_ID', 'APPLE_KEY_ID', 'APPLE_KEY_FILE',
         'APPLE_TEAM_ID', 'APPLE_PUSH_KEY_ID', 'APPLE_PUSH_KEY_FILE')
NO_RESTART = tuple(STARTS) + APPLE


def problem(name, value, known):
    """Why this can't be saved, or None."""
    if name not in known and name not in STARTS and name not in APPLE:
        return f'{name} is not a setting in the file. Check the spelling.'
    if not value:
        return 'Nothing was entered. Nothing changed.'
    if any(c.isspace() for c in value):
        return 'That has a space or line break in it, so it is not one secret. Nothing changed.'
    starts = STARTS.get(name)
    if starts and not value.startswith(starts):
        return f'A {name} starts with {" or ".join(starts)}. Nothing changed.'
    return None


def store(path, name, value):
    """Write one setting, leaving every other key as it is."""
    with open(path) as f:
        saved = json.load(f)
    saved[name] = value
    handle, fresh = tempfile.mkstemp(dir=os.path.dirname(path), prefix='.config-', suffix='.json')
    with os.fdopen(handle, 'w') as f:
        json.dump(saved, f, indent=4)
    shutil.copymode(path, fresh)
    os.replace(fresh, path)


def kind(name, value):
    """What was saved, in words that give nothing of it away."""
    if name in STARTS and name.endswith('_SECRET_KEY'):
        return 'a live key' if '_live_' in value else 'a test key'
    return f'{len(value)} characters'


def main(argv, ask=getpass.getpass, path=CONFIG, out=print):
    if len(argv) != 1:
        out('Usage: set_secret.py NAME   (for example STRIPE_LIVE_SECRET_KEY)')
        return 2
    name = argv[0].strip().upper()
    try:
        with open(path) as f:
            known = json.load(f)
    except (OSError, ValueError) as error:
        out(f"Can't read {path}: {error}")
        return 1
    value = ask(f'Paste {name} and press Enter (it will not be shown): ').strip()
    wrong = problem(name, value, known)
    if wrong:
        out(wrong)
        return 1
    store(path, name, value)
    out(f'{name} saved ({kind(name, value)}).'
        + ('' if name in NO_RESTART else ' Restart the site for it to take effect.'))
    return 0


if __name__ == '__main__':
    sys.exit(main(sys.argv[1:]))
