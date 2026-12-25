"""The pages the phone app's browser is sent to before any other: one
signs that browser in from a one-time link, the other hands it the car
someone with no account looked up in the app (garagesystem/inapp.py)."""
from datetime import datetime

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


@app_pages.route('/app/order/<token>')
@limiter.limit('60 per hour')
def open_visitor_link(token):
    """Someone with no account, in the app, wants a report on the car they
    looked up there. This browser is told of that car and sent to the
    report's order page, where it is paid for and an account made to read
    it. What is bought here is bought in the app."""
    found = inapp.take_visitor_link(token)
    if found is None:
        flash('That link has run out. Open it from the app again.', 'info')
        return redirect(url_for('main.index'))
    registration, image, want, token_id = found
    logout_user()
    session.clear()
    session['visitor_car'] = {'registration': registration, 'image': image, 'at': datetime.utcnow().isoformat()}
    session['via_app'] = True
    session['app_token'] = token_id
    if want in ('valuation', 'forecast'):
        # As the valuation page's own plate box leaves it (main.routes.visitor_lookup).
        session['visitor_wants'] = want
        return redirect(url_for('shop.valuation', forecast=1 if want == 'forecast' else None))
    return redirect(url_for('shop.check'))
