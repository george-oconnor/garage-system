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
"""
import smtplib
from email.message import EmailMessage

import requests
from flask import current_app

# Messages "sent" while TESTING: dicts of to / subject / body.
outbox = []


def _backend():
    cfg = current_app.config
    return cfg.get('MAIL_BACKEND') or (
        'smtp' if cfg.get('SMTP_HOST') else 'graph' if cfg.get('MSGRAPH_SENDER') else 'console')


def mail_configured():
    """Can real email be sent? Sign-up needs it, for the verification link."""
    return current_app.testing or _backend() in ('smtp', 'graph')


def send_email(to, subject, body):
    """Send a plain-text email. True if it was handed to the provider."""
    if current_app.testing:
        outbox.append({'to': to, 'subject': subject, 'body': body})
        return True
    backend = _backend()
    try:
        if backend == 'smtp':
            return _send_smtp(to, subject, body)
        if backend == 'graph':
            return _send_graph(to, subject, body)
        current_app.logger.info(f'[mail:console] To: {to}\nSubject: {subject}\n\n{body}')
        return True
    except (requests.exceptions.RequestException, smtplib.SMTPException, OSError) as exc:
        current_app.logger.warning(f'Email not sent ({backend}): {exc}')
        return False


def _send_smtp(to, subject, body):
    cfg = current_app.config
    msg = EmailMessage()
    msg['From'] = cfg.get('MAIL_FROM') or cfg.get('SMTP_USERNAME')
    msg['To'] = to
    msg['Subject'] = subject
    msg.set_content(body)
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


def _send_graph(to, subject, body):
    sender = current_app.config.get('MSGRAPH_SENDER')
    token = _graph_token() if sender else None
    if not token:
        current_app.logger.warning('Email not sent: Microsoft Graph is not fully configured.')
        return False
    response = requests.post(
        f'https://graph.microsoft.com/v1.0/users/{sender}/sendMail',
        json={'message': {'subject': subject, 'body': {'contentType': 'Text', 'content': body},
                          'toRecipients': [{'emailAddress': {'address': to}}]},
              'saveToSentItems': 'false'},
        headers={'Authorization': f'Bearer {token}'},
        timeout=10,
    )
    if response.status_code >= 300:
        current_app.logger.warning(f'Microsoft Graph sendMail failed: HTTP {response.status_code} {response.text[:500]}')
        return False
    return True
