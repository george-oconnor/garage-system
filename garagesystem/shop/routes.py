"""Where a card payment comes back to: the customer's browser after paying,
and Stripe's own calls. The work is in garagesystem/payments.py."""
from flask import Blueprint, abort, current_app, flash, redirect, render_template, request, url_for
from flask_login import current_user, login_required

from garagesystem import csrf, db, limiter, memberships, payments, tiers
from garagesystem.cars import reports
from garagesystem.models import Car, Purchase
from garagesystem.tenancy import current_garage, garage_id

shop = Blueprint('shop', __name__)


def euro(cents):
    return f'€{cents / 100:.2f}'


@shop.route('/purchases/<int:purchase_id>/return')
@login_required
def purchase_return(purchase_id):
    """Back from Stripe's payment page. Asks Stripe whether it was paid
    rather than believing the address, orders the report if so, and sends
    them on to it."""
    purchase = Purchase.query.filter_by(id=purchase_id, garage_id=garage_id()).first()
    if purchase is None:
        abort(404)
    if purchase.status in ('created', 'paid'):
        session = payments.read_session(purchase)
        if session is not None:
            payments.settle(purchase, session)

    kind = reports.KINDS.get(purchase.kind)
    name = kind.name if kind else 'Your report'
    car = db.session.get(Car, purchase.car_id) if purchase.car_id else None
    back = url_for('cars.view_car', car_id=car.id) if car else url_for('main.home')
    if purchase.status == 'delivered' and car is not None and purchase.report_id:
        return redirect(url_for('cars.view_report', car_id=car.id, report_id=purchase.report_id))
    if purchase.status == 'paid':
        # Paid, and the report is being fetched (by Stripe's call, most likely).
        return render_template('shop/waiting.html', title=name, name=name, back=back)
    if purchase.status == 'refunded':
        # purchase.error is the supplier's own wording, kept for the Admin page.
        flash(f"There was a problem fetching the {name.lower()} for your car. "
              f"You have been refunded {euro(purchase.amount_cents)}.", 'refund')
    elif purchase.status == 'refund_due':
        flash(f"There was a problem fetching the {name.lower()} for your car. "
              f"Your {euro(purchase.amount_cents)} will be refunded.", 'refund')
    else:
        flash('No payment was taken.', 'info')
        if car is not None and kind is not None:
            return redirect(url_for('cars.order_report', car_id=car.id, kind=kind.key))
    return redirect(back)


# ── Memberships ─────────────────────────────────────────────

@shop.route('/membership/start', methods=['POST'])
@login_required
@limiter.limit('20 per hour')
def membership_start():
    """A button on the pricing page: off to Stripe to pay for a tier. A
    garage that already has a membership goes to Stripe's manage pages
    instead, where a change of plan is charged or credited for the difference."""
    tier = tiers.TIERS.get(request.form.get('tier'))
    interval = request.form.get('interval')
    if not memberships.open_to(current_user) or tier is None or not tier.month_cents or interval not in memberships.INTERVALS:
        abort(404)
    garage = current_garage()
    try:
        if memberships.has_membership(garage):
            return redirect(memberships.portal(garage, url_for('shop.membership_back', _external=True)), code=303)
        return redirect(memberships.start(
            garage, current_user, tier, interval,
            return_url=url_for('shop.membership_return', _external=True),
            cancel_url=url_for('main.pricing', _external=True)), code=303)
    except payments.PaymentError as e:
        current_app.logger.error(f'membership for garage {garage.id}: {e}')
        flash("Card payment isn't working just now. Nothing was charged.", 'danger')
        return redirect(url_for('main.pricing'))


@shop.route('/membership/return')
@login_required
def membership_return():
    """Back from paying. Asks Stripe what the payment page made rather than
    believing the address."""
    garage = current_garage()
    try:
        joined = memberships.finish(garage, request.args.get('session_id', ''))
    except payments.PaymentError as e:
        current_app.logger.warning(f'membership return for garage {garage.id}: {e}')
        joined = memberships.has_membership(garage)
    if joined:
        flash(f"You're on {tiers.of(garage).name}.", 'success')
    else:
        flash('No payment was taken.', 'info')
    return redirect(url_for('users.account') if joined else url_for('main.pricing'))


@shop.route('/membership/manage', methods=['POST'])
@login_required
@limiter.limit('30 per hour')
def membership_manage():
    """Stripe's own pages: change plan, change card, invoices, cancel."""
    garage = current_garage()
    if not memberships.has_membership(garage):
        abort(404)
    try:
        return redirect(memberships.portal(garage, url_for('shop.membership_back', _external=True)), code=303)
    except payments.PaymentError as e:
        current_app.logger.error(f'membership portal for garage {garage.id}: {e}')
        flash("That isn't working just now. Try again in a minute.", 'danger')
        return redirect(url_for('users.account'))


@shop.route('/membership/back')
@login_required
def membership_back():
    """Back from Stripe's manage pages: pick up whatever they changed."""
    garage = current_garage()
    try:
        memberships.sync(garage)
    except payments.PaymentError as e:
        current_app.logger.warning(f'membership sync for garage {garage.id}: {e}')
    return redirect(url_for('users.account'))


@shop.route('/stripe/webhook', methods=['POST'])
@limiter.exempt
def stripe_webhook():
    """Stripe telling the site about a payment. Only calls signed with the
    webhook's secret are listened to."""
    event = payments.verify_event(request.get_data(), request.headers.get('Stripe-Signature', ''))
    if event is None:
        abort(400)
    payments.handle_event(event)
    return '', 204


csrf.exempt(stripe_webhook)     # Stripe has no session; its signature is the check
