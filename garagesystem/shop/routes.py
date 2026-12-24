"""Where a card payment comes back to: the customer's browser after paying,
and Stripe's own calls. The work is in garagesystem/payments.py."""
from flask import Blueprint, abort, flash, redirect, render_template, request, url_for
from flask_login import login_required

from garagesystem import csrf, db, limiter, payments
from garagesystem.cars import reports
from garagesystem.models import Car, Purchase
from garagesystem.tenancy import garage_id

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
