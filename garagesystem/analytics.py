"""Google Analytics, behind cookie consent.

Off unless GA_MEASUREMENT_ID is set. When it is, every page carries the
consent banner and static/consent.js, which loads Analytics only after the
visitor agrees.

Pages whose address contains a secret (a password reset, email confirmation
or unsubscribe link) are never measured: the banner still works there, but
the script isn't given the measurement id. Everywhere else Google is told the
route's pattern, not the real address, so ids and tokens stay out of it.
"""
from flask import current_app, request

# Endpoints reached by a secret link.
UNMEASURED_ENDPOINTS = frozenset({
    'users.reset_token', 'users.verify_email', 'users.unsubscribe_reminders',
})


def measurement_id():
    return (current_app.config.get('GA_MEASUREMENT_ID') or '').strip()


def analytics_context():
    """Template values for the consent banner and script; {} when Analytics
    isn't configured."""
    ga_id = measurement_id()
    if not ga_id:
        return {'analytics': None}
    rule = request.url_rule
    return {'analytics': {
        'id': '' if request.endpoint in UNMEASURED_ENDPOINTS else ga_id,
        'page_path': rule.rule if rule is not None else '/(not found)',
        'page_name': request.endpoint or 'not-found',
    }}
