from urllib.parse import urlparse

from flask import Blueprint, current_app, render_template, request, redirect, flash, jsonify, url_for
from flask_wtf.csrf import CSRFError
from sentry_sdk import last_event_id

from garagesystem.tenancy import CarLocked

errors = Blueprint('errors', __name__)


@errors.app_errorhandler(404)
def error_404(error):
    return render_template('errors/404.html', title='Page Not Found'), 404


@errors.app_errorhandler(403)
def error_403(error):
    return render_template('errors/404.html', title='Access Denied'), 403


@errors.app_errorhandler(500)
def error_500(error):
    event_id = last_event_id()
    return render_template('errors/500.html', title='Server Error', event_id=event_id), 500


def _back_or_home():
    back = request.referrer
    # Only bounce back to a page on this site.
    if back and urlparse(back).netloc == request.host:
        return redirect(back)
    return redirect(url_for('main.home'))


@errors.app_errorhandler(429)
def too_many_requests(error):
    """A rate limit was hit (login, sign-up, password reset)."""
    return render_template('errors/429.html', title='Too Many Attempts'), 429


@errors.app_errorhandler(413)
def too_large(error):
    """An upload over MAX_CONTENT_LENGTH."""
    limit_mb = current_app.config['MAX_CONTENT_LENGTH'] // (1024 * 1024)
    flash(f'That file is too big, so nothing was saved. The limit is {limit_mb} MB.', 'danger')
    return _back_or_home()


@errors.app_errorhandler(CarLocked)
def car_locked(error):
    """Something on a car the plan doesn't cover: its own page says so."""
    if request.method != 'GET':
        flash(f'{error} Nothing was saved.', 'warning')
    return redirect(url_for('cars.view_car', car_id=error.car.id))


@errors.app_errorhandler(CSRFError)
def csrf_error(error):
    """A POST without a valid CSRF token: usually a form left open across a
    logout or server restart. Send the person back to retry rather than
    showing a bare 400."""
    if request.is_json or request.accept_mimetypes.best == 'application/json':
        return jsonify({'ok': False, 'error': 'Your session expired. Reload the page and try again.'}), 400
    flash('That form had expired, so nothing was saved. Please try again.', 'warning')
    return _back_or_home()
