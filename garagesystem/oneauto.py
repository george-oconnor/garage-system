"""One call to One Auto API, for the services that aren't a report on a car
(those go through garagesystem/cars/reports.py, the plate lookup through
garagesystem/cars/utils.py).

Every service answers {"success": bool, "result": ..., "error": "..."}; only
a 200 is charged for. Some prepare their answer and say 202 until it is
ready, and are asked again.
"""
import time

import requests
from flask import current_app


def configured():
    return bool(current_app.config.get('ONEAUTOAPI_API_KEY'))


def ask(path, params, waits=()):
    """GET a service. Returns (result, error): result is the answer's
    "result" (a dict or a list), or None with a few words on why not.
    'nothing' is the provider having no such vehicle; anything else is a
    fault, theirs or ours. waits: seconds to pause before asking again
    while the answer is still being prepared."""
    if not configured():
        return None, 'off'
    base = (current_app.config.get('ONEAUTOAPI_BASE_URL') or 'https://api.oneautoapi.com').rstrip('/')
    headers = {'x-api-key': current_app.config.get('ONEAUTOAPI_API_KEY', '')}
    response = None
    try:
        for wait in (0,) + tuple(waits):
            if wait:
                time.sleep(wait)
            response = requests.get(base + path, params=params, headers=headers, timeout=12)
            if response.status_code != 202:
                break
    except requests.exceptions.RequestException as exc:
        current_app.logger.warning(f'oneauto {path}: {type(exc).__name__}')
        return None, 'unreachable'
    if response.status_code == 202:
        return None, 'slow'
    if response.status_code == 204:
        return None, 'nothing'
    try:
        body = response.json()
    except ValueError:
        body = {}
    result = body.get('result') if isinstance(body, dict) else None
    if response.status_code in (200, 206) and result and body.get('success') is not False:
        return result, None
    detail = str(body.get('error') or '')[:200] if isinstance(body, dict) else ''
    if not detail and isinstance(result, dict) and isinstance(result.get('error'), dict):
        # The image service puts its reasons here: {"error": {"message": ..., "issue_list": [...]}}
        said = result['error']
        detail = '; '.join(str(x) for x in (said.get('issue_list') or [said.get('message') or '']))[:200]
    current_app.logger.warning(f'oneauto {path}: HTTP {response.status_code}: {detail}')
    if response.status_code in (200, 206, 404) or 'not found' in detail.lower() or 'no data' in detail.lower():
        return None, 'nothing'
    return None, f'HTTP {response.status_code}'
