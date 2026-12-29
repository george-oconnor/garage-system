"""The pages the phone app's browser is sent to before any other: one
signs that browser in from a one-time link, another hands it the car
someone with no account looked up in the app (garagesystem/inapp.py). And
the two around paying for a report ordered on the app's own screen
(api.routes.order): on to Stripe's page, and back from it."""
from datetime import datetime

from flask import Blueprint, abort, flash, redirect, render_template, session, url_for
from flask_login import current_user, login_required, login_user, logout_user

from garagesystem import analytics, inapp, limiter, payments
from garagesystem.models import Purchase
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


def _mine(purchase_id):
    purchase = Purchase.query.filter_by(id=purchase_id, user_id=current_user.id).first()
    if purchase is None:
        abort(404)
    return purchase


@app_pages.route('/app/pay/<int:purchase_id>')
@login_required
@limiter.limit('60 per hour')
def pay(purchase_id):
    """On to Stripe's page for an order the app has just made."""
    purchase = _mine(purchase_id)
    page = payments.read_session(purchase) if purchase.status == 'created' else None
    if page and page.get('status') == 'open' and page.get('url'):
        return redirect(page['url'], code=303)
    return redirect(url_for('app_pages.paid', purchase_id=purchase.id))


@app_pages.route('/app/paid/<int:purchase_id>')
@login_required
@limiter.limit('120 per hour')
def paid(purchase_id):
    """Back from Stripe's page, paid or not. The report itself is read in
    the app, so this says how it went and leads back there."""
    from garagesystem.cars import norecord, reports
    from garagesystem.shop.routes import ask_stripe
    purchase = _mine(purchase_id)
    ask_stripe(purchase)
    if purchase.status in ('paid', 'delivered'):
        analytics.bought(purchase)
    elif purchase.status in ('refunded', 'refund_due'):
        analytics.refunded(purchase)
    kind = reports.KINDS.get(purchase.kind)
    name = kind.name if kind else 'Report'
    return render_template('api/paid.html', title=name, name=name, purchase=purchase,
                           sorry=norecord.sorry(kind), why=norecord.why(kind, purchase.none_held), money=norecord.money(purchase))
