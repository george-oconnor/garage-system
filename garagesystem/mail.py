"""Sending email.

Everything goes through send_email(), so the provider is a configuration
choice (MAIL_BACKEND):

- smtp     any transactional provider's SMTP details (SMTP_HOST, ...)
- graph    a Microsoft 365 mailbox through the Graph API (MSGRAPH_*)
- console  log the message instead of sending it (development)

With MAIL_BACKEND unset, SMTP is used if SMTP_HOST is set, then Graph if
MSGRAPH_SENDER is set, otherwise console. Under TESTING, messages are
collected in `outbox` and nothing is sent.

send_email() never raises: it returns False and logs if the message couldn't
be sent, so a mail outage doesn't turn a page into an error.

Every message goes out twice over: the plain text it was written as, and the
same thing laid out in the site's colours (dress(), or a layout of the
caller's own through shell()). Mail programs show the second and fall back to
the first. The layout is tables and inline styles, because that is what mail
programs agree on.
"""
import re
import smtplib
from email.message import EmailMessage
from html import escape

import requests
from flask import current_app

# Messages "sent" while TESTING: dicts of to / subject / body / html.
outbox = []

NAVY, SKY, INK, MUTE, PAGE = '#002041', '#1c91d4', '#0b1f33', '#56677a', '#f3f5f8'
FONT = "-apple-system, BlinkMacSystemFont, 'Segoe UI', Roboto, Helvetica, Arial, sans-serif"
_URL = re.compile(r'https?://[^\s<>"]+')


def button(label, url):
    """A link drawn as the site's blue button."""
    return (f'<table role="presentation" cellpadding="0" cellspacing="0" border="0" style="margin: 8px 0 20px;"><tr>'
            f'<td bgcolor="{SKY}" style="border-radius: 10px;">'
            f'<a href="{escape(url, quote=True)}" style="display: inline-block; padding: 12px 22px; font-family: {FONT}; '
            f'font-size: 16px; font-weight: 600; color: #ffffff; text-decoration: none; border-radius: 10px;">{escape(label)}</a>'
            '</td></tr></table>')


def paragraph(html, small=False):
    size = 'font-size: 14px; line-height: 21px; color: ' + MUTE if small else 'font-size: 16px; line-height: 24px; color: ' + INK
    return f'<p style="margin: 0 0 16px; font-family: {FONT}; {size};">{html}</p>'


def _linked(text):
    """Escaped text, with any web address in it made a link that shows the
    address without its https://."""
    out, at = [], 0
    for found in _URL.finditer(text):
        url = found.group().rstrip('.,)')
        out.append(escape(text[at:found.start()]))
        shown = re.sub(r'^https?://', '', url)
        out.append(f'<a href="{escape(url, quote=True)}" style="color: #0f5f93;">{escape(shown if len(shown) < 60 else shown[:57] + "...")}</a>')
        at = found.start() + len(url)
    out.append(escape(text[at:]))
    return ''.join(out)


def shell(inside, foot=''):
    """A whole HTML email: the site's name on a navy band, `inside` on a
    white card under it, and `foot` (small print) below the card."""
    name = escape(current_app.config.get('APP_NAME', 'Too Many Cars'))
    foot_row = (f'<tr><td style="padding: 18px 28px 0; font-family: {FONT}; font-size: 13px; line-height: 20px; color: {MUTE};">'
                f'{foot}</td></tr>') if foot else ''
    return (
        '<!DOCTYPE html><html lang="en"><head><meta charset="utf-8">'
        '<meta name="viewport" content="width=device-width, initial-scale=1"><meta name="color-scheme" content="light only">'
        f'<title>{name}</title></head>'
        f'<body style="margin: 0; padding: 0; background: {PAGE};">'
        f'<table role="presentation" width="100%" cellpadding="0" cellspacing="0" border="0" bgcolor="{PAGE}"><tr>'
        '<td align="center" style="padding: 24px 12px 32px;">'
        '<table role="presentation" width="100%" cellpadding="0" cellspacing="0" border="0" style="max-width: 560px;">'
        f'<tr><td bgcolor="{NAVY}" style="padding: 20px 28px; border-radius: 16px 16px 0 0; font-family: {FONT}; '
        f'font-size: 20px; font-weight: 700; color: #ffffff;">{name}</td></tr>'
        f'<tr><td bgcolor="#ffffff" style="padding: 28px 28px 12px; border-radius: 0 0 16px 16px;">{inside}</td></tr>'
        f'{foot_row}'
        '</table></td></tr></table></body></html>')


def dress(body, link=None):
    """The HTML twin of a plain-text message: its paragraphs on the site's
    card. `link` is (label, url): where that address stands on a line of its
    own in the text, the button stands instead."""
    label, url = link or (None, None)
    parts = []
    for block in re.split(r'\n\s*\n', body.strip()):
        lines = [line.strip() for line in block.split('\n') if line.strip()]
        has_button = url is not None and url in lines
        lines = [line for line in lines if line != url]
        if lines:
            parts.append(paragraph('<br>'.join(_linked(line) for line in lines)))
        if has_button:
            parts.append(button(label, url))
    return shell(''.join(parts))


def _backend():
    cfg = current_app.config
    return cfg.get('MAIL_BACKEND') or (
        'smtp' if cfg.get('SMTP_HOST') else 'graph' if cfg.get('MSGRAPH_SENDER') else 'console')


def mail_configured():
    """Can real email be sent? Sign-up needs it, for the verification link."""
    return current_app.testing or _backend() in ('smtp', 'graph')


def send_email(to, subject, body, link=None, html=None):
    """Send an email: `body` as its plain text, and an HTML version beside
    it, which is `html` if the caller laid one out and otherwise the body
    dressed, with `link` (label, url) as its button. True if it was handed
    to the provider."""
    html = html or dress(body, link)
    if current_app.testing:
        outbox.append({'to': to, 'subject': subject, 'body': body, 'html': html})
        return True
    backend = _backend()
    try:
        if backend == 'smtp':
            return _send_smtp(to, subject, body, html)
        if backend == 'graph':
            return _send_graph(to, subject, html)
        current_app.logger.info(f'[mail:console] To: {to}\nSubject: {subject}\n\n{body}')
        return True
    except (requests.exceptions.RequestException, smtplib.SMTPException, OSError) as exc:
        current_app.logger.warning(f'Email not sent ({backend}): {exc}')
        return False


def _send_smtp(to, subject, body, html):
    cfg = current_app.config
    msg = EmailMessage()
    msg['From'] = cfg.get('MAIL_FROM') or cfg.get('SMTP_USERNAME')
    msg['To'] = to
    msg['Subject'] = subject
    msg.set_content(body)
    msg.add_alternative(html, subtype='html')
    port = int(cfg.get('SMTP_PORT') or 587)
    smtp_class = smtplib.SMTP_SSL if port == 465 else smtplib.SMTP
    with smtp_class(cfg['SMTP_HOST'], port, timeout=10) as smtp:
        if port != 465:
            smtp.starttls()
        if cfg.get('SMTP_USERNAME'):
            smtp.login(cfg['SMTP_USERNAME'], cfg.get('SMTP_PASSWORD') or '')
        smtp.send_message(msg)
    return True


def _graph_token():
    """Application-only access token via the client credentials grant."""
    cfg = current_app.config
    tenant_id, client_id, client_secret = (
        cfg.get('MSGRAPH_TENANT_ID'), cfg.get('MSGRAPH_CLIENT_ID'), cfg.get('MSGRAPH_CLIENT_SECRET'))
    if not (tenant_id and client_id and client_secret):
        return None
    response = requests.post(
        f'https://login.microsoftonline.com/{tenant_id}/oauth2/v2.0/token',
        data={'client_id': client_id, 'client_secret': client_secret,
              'scope': 'https://graph.microsoft.com/.default', 'grant_type': 'client_credentials'},
        timeout=10,
    )
    response.raise_for_status()
    return response.json()['access_token']


def _send_graph(to, subject, html):
    # Graph takes one body, so it gets the laid-out one.
    sender = current_app.config.get('MSGRAPH_SENDER')
    token = _graph_token() if sender else None
    if not token:
        current_app.logger.warning('Email not sent: Microsoft Graph is not fully configured.')
        return False
    response = requests.post(
        f'https://graph.microsoft.com/v1.0/users/{sender}/sendMail',
        json={'message': {'subject': subject, 'body': {'contentType': 'HTML', 'content': html},
                          'toRecipients': [{'emailAddress': {'address': to}}]},
              'saveToSentItems': 'false'},
        headers={'Authorization': f'Bearer {token}'},
        timeout=10,
    )
    if response.status_code >= 300:
        current_app.logger.warning(f'Microsoft Graph sendMail failed: HTTP {response.status_code} {response.text[:500]}')
        return False
    return True
