"""The one page the phone app's browser is sent to before any other: it
signs that browser in from a one-time link (garagesystem/inapp.py)."""
from flask import Blueprint, flash, redirect, session, url_for
from flask_login import login_user, logout_user

from garagesystem import inapp, limiter
from garagesystem.users.utils import safe_next

app_pages = Blueprint('app_pages', __name__)


@app_pages.route('/app/open/<token>')
@limiter.limit('60 per hour')
def open_link(token):
    found = inapp.take_link(token)
    if found is None:
        flash('That link has been used. Open it from the app again.', 'info')
        return redirect(url_for('users.login'))
    device, path, token_id = found
    # Whoever this browser was before, it is this phone's owner now.
    logout_user()
    session.clear()
    login_user(device.user)
    session['via_app'] = device.id
    session['app_token'] = token_id
    return redirect(safe_next(path, url_for('main.home')))
