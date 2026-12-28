from datetime import datetime

from flask import Blueprint, current_app, render_template, request, redirect, session, url_for, flash, send_file
from flask_login import login_user, logout_user, login_required, current_user

from garagesystem import bcrypt, checks, db, limiter, memberships, payments, sharing, tiers, units
from garagesystem.models import User
from garagesystem.tenancy import create_user_with_garage
from garagesystem.account import delete_account, deletion_blocker, export_zip, purge_stale_data
from garagesystem.tenancy import current_garage
from garagesystem.reminders import user_from_unsubscribe_token
from garagesystem.users.forms import (
    ChangePasswordForm, DeleteAccountForm, LoginForm, NameForm, RegisterForm, RequestResetForm, ResetPasswordForm,
)
from garagesystem.users.utils import (
    registration_open, safe_next, send_already_registered_email, send_password_changed_email,
    send_password_reset_email,
    send_verification_email, turnstile_enabled, turnstile_passed,
)

users = Blueprint('users', __name__)

# A hash to check against when the account doesn't exist, so a wrong email
# takes as long to refuse as a wrong password.
_DUMMY_HASH = None


def _find_user(email):
    """By email address, in any case."""
    email = (email or '').strip().lower()
    if not email:
        return None
    return User.query.filter(db.func.lower(User.email) == email).first()


def _password_matches(user, password):
    global _DUMMY_HASH
    if user is None:
        if _DUMMY_HASH is None:
            _DUMMY_HASH = bcrypt.generate_password_hash('not a real password').decode('utf-8')
        bcrypt.check_password_hash(_DUMMY_HASH, password)
        return False
    try:
        return bcrypt.check_password_hash(user.password, password)
    except ValueError:
        # The stored value isn't a bcrypt hash; nothing can match it.
        return False


def _login_account_key():
    """Rate-limit key for the account being logged in to, whoever is trying."""
    return 'login:' + (request.form.get('email') or '').strip().lower()[:120]


@users.route('/login', methods=['GET', 'POST'])
@limiter.limit('10 per minute; 60 per hour', methods=['POST'])
@limiter.limit('10 per 15 minutes', methods=['POST'], key_func=_login_account_key)
def login():
    if current_user.is_authenticated:
        return redirect(url_for('main.home'))

    # First-time setup: redirect to register if no users exist
    if User.query.count() == 0:
        flash('No account found. Please create one to get started.', 'info')
        return redirect(url_for('users.register'))

    form = LoginForm()
    if form.validate_on_submit():
        user = _find_user(form.email.data)
        if _password_matches(user, form.password.data):
            if not user.is_verified:
                # They know the password, so it's safe to say so, and to send
                # the link again (at most once every few minutes).
                send_verification_email(user)
                db.session.commit()
                flash('Please confirm your email address first. We have sent the link to '
                      f'{user.email}; check your spam folder if you can\'t see it.', 'warning')
                return redirect(url_for('users.login'))
            login_user(user, remember=form.remember.data)
            held = checks.waiting_for(user, session)
            if held is not None:
                return redirect(checks.collect_url(held))
            invited = sharing.waiting_for(session)
            if invited is not None:
                return redirect(url_for('people.join', token=invited.token))
            if session.get('quick_bought'):
                return redirect(url_for('quick.bought', token=session['quick_bought']))   # bought before they had an account
            car = _take_waiting_car(user)
            if car is not None:
                return car
            return redirect(safe_next(request.args.get('next'), url_for('main.home')))
        flash('Invalid email or password.', 'danger')

    from garagesystem.cars.lookup import waiting_car
    if waiting_car(session):
        # They looked a car up on the front page and have an account already:
        # log in beside it, so it isn't lost on the way.
        if request.method == 'POST':
            from garagesystem.main.routes import your_car_page
            return your_car_page(login_form=form)
        return redirect(url_for('main.your_car', login=1))
    return render_template('users/login.html', title='Login', form=form, registration_open=registration_open())


def car_stop(user, car):
    """Where someone lands with the car they looked up: its page, or the
    order page of the report they came for (the valuation page's plate box
    notes it in the session; main.visitor_lookup)."""
    from garagesystem.cars import reports
    wanted = reports.KINDS.get(session.pop('visitor_wants', None) or '')
    if wanted is not None and wanted in reports.on_offer(user):
        return url_for('cars.order_report', car_id=car.id, kind=wanted.key)
    return url_for('cars.view_car', car_id=car.id)


def _typed_km():
    """The mileage typed beside the looked-up car, in km. It is asked for but
    never insisted on: left empty, or not a reading, it is just not kept."""
    return checks.to_km(request.form.get('mileage'), request.form.get('unit'))


def _take_waiting_car(user):
    """After logging in: put the car this browser looked up on the front page
    into the person's garage and go to it. None if there is no such car."""
    from garagesystem.cars.lookup import add_visitor_car, normalise_registration, waiting_car
    looked_up = waiting_car(session)
    session.pop('visitor_car', None)
    garage = user.garage
    if not looked_up or garage is None:
        return None
    reg = normalise_registration(looked_up['registration'])
    for car in garage.cars:
        if normalise_registration(car.registration) == reg:
            return redirect(car_stop(user, car))        # already theirs
    if not tiers.room_for_a_car(garage):
        return tiers.needs_upgrade('car', garage)
    car = add_visitor_car(user, garage.id, reg, looked_up.get('image'), km=_typed_km())
    if car is None:
        return None
    db.session.commit()
    flash(f'{car.registration} added to your garage.', 'success')
    return redirect(car_stop(user, car))


@users.route('/logout')
@login_required
def logout():
    logout_user()
    return redirect(url_for('users.login'))


@users.route('/register', methods=['GET', 'POST'])
@limiter.limit('5 per hour; 20 per day', methods=['POST'])
def register():
    if current_user.is_authenticated:
        return redirect(url_for('main.home'))

    # With no accounts at all this is first-time setup: the account created is
    # the site administrator, and is trusted without an email round trip.
    first_account = User.query.count() == 0
    if not first_account and not registration_open():
        flash('Registration is not available.', 'danger')
        return redirect(url_for('users.login'))

    form = RegisterForm()
    use_turnstile = turnstile_enabled() and not first_account
    if form.validate_on_submit():
        if not first_account and not form.accept_terms.data:
            form.accept_terms.errors.append('Please agree to the terms and privacy policy to create an account.')
        elif use_turnstile and not turnstile_passed():
            flash('We couldn\'t confirm you\'re not a robot. Please try again.', 'danger')
        else:
            if not first_account:
                purge_stale_data()   # housekeeping: unconfirmed accounts, old lookup records
            email = form.email.data.strip().lower()
            existing = User.query.filter(db.func.lower(User.email) == email).first()
            if first_account:
                hashed_pw = bcrypt.generate_password_hash(form.password.data).decode('utf-8')
                create_user_with_garage(form.first_name.data, email, hashed_pw, is_admin=True, verified=True,
                                        last_name=form.last_name.data)
                db.session.commit()
                flash('Account created. You can now log in.', 'success')
                return redirect(url_for('users.login'))
            if existing:
                # Same page as a new sign-up; the address's owner gets told by email.
                if existing.is_verified:
                    send_already_registered_email(existing)
                else:
                    send_verification_email(existing)
                    db.session.commit()
            else:
                hashed_pw = bcrypt.generate_password_hash(form.password.data).decode('utf-8')
                user = create_user_with_garage(form.first_name.data, email, hashed_pw, last_name=form.last_name.data)
                user.terms_accepted_at = datetime.utcnow()
                db.session.flush()
                # The car they looked up on the front page goes with them,
                # unless they paid to have it checked: that one isn't theirs.
                looked_up = session.pop('visitor_car', None)
                if looked_up and not session.get(checks.SESSION_KEY):
                    from garagesystem.cars.lookup import add_visitor_car
                    add_visitor_car(user, user.garage.id, looked_up.get('registration'), looked_up.get('image'),
                                    km=_typed_km())
                send_verification_email(user)
                db.session.commit()
            return render_template('users/check_email.html', title='Check your email', email=email)

    if request.method == 'POST' and request.form.get('with_car') and session.get('visitor_car'):
        # They signed up beside the car they looked up: show the mistake there.
        from garagesystem.main.routes import your_car_page
        return your_car_page(form)
    return render_template(
        'users/register.html', title='Create Account', form=form, first_account=first_account,
        turnstile_site_key=current_app.config['TURNSTILE_SITE_KEY'] if use_turnstile else None,
    )


@users.route('/verify/<token>', methods=['GET', 'POST'])
@limiter.limit('30 per hour')
def verify_email(token):
    # A link asked for from the phone app (send_verification_email) ends by
    # handing them back to it, where they sign in.
    from_app = request.args.get('via') == 'app'
    user = User.verify_verification_token(token)
    if user is None:
        flash('That confirmation link is invalid or has expired. Log in to be sent a new one.', 'warning')
        return redirect(url_for('users.login'))
    if not user.is_verified:
        # Opening the link only asks. Mail scanners follow every link in a
        # message, and one of those must not be able to confirm an address
        # its owner never saw; it takes pressing the button.
        if request.method != 'POST':
            return render_template('users/confirm_email.html', title='Confirm your email', email=user.email)
        user.email_verified_at = datetime.utcnow()
        db.session.commit()
        from garagesystem import vouchers
        free = vouchers.hand_over(user)         # a report set aside for them before they joined
        # Pressing the button in a link sent to their address is proof enough
        # to let them straight in, this once. The link does nothing more after.
        if not current_user.is_authenticated:
            login_user(user)
            if from_app:
                return render_template('users/confirmed_app.html', title='Email confirmed')
            flash('Email confirmed. Welcome!' + (f" You have a free {' and a free '.join(free)}." if free else ''), 'success')
            held = checks.waiting_for(user, session)
            if held is not None:
                return redirect(checks.collect_url(held))
            invited = sharing.waiting_for(session)
            if invited is not None:
                return redirect(url_for('people.join', token=invited.token))
            if session.get('quick_bought'):
                return redirect(url_for('quick.bought', token=session['quick_bought']))   # bought before they had an account
            cars = user.garage.cars if user.garage else []
            if len(cars) == 1:
                return redirect(car_stop(user, cars[0]))
            return redirect(url_for('main.home'))
    if from_app:
        return render_template('users/confirmed_app.html', title='Email confirmed')
    if current_user.is_authenticated:
        return redirect(url_for('main.home'))
    flash('Email confirmed. You can now log in.', 'success')
    return redirect(url_for('users.login'))


@users.route('/reset_password', methods=['GET', 'POST'])
@limiter.limit('5 per hour', methods=['POST'])
def reset_request():
    form = RequestResetForm()
    if form.validate_on_submit():
        user = _find_user(form.email.data)
        if user:
            token = user.get_reset_token()
            reset_url = url_for('users.reset_token', token=token, _external=True)
            send_password_reset_email(user, reset_url)
        # Same message whether or not the email exists, so we don't leak which emails are registered.
        flash('If an account exists for that email, a reset link has been sent.', 'info')
        return redirect(url_for('users.login'))

    return render_template('users/reset_request.html', title='Reset Password', form=form)


@users.route('/reset_password/<token>', methods=['GET', 'POST'])
@limiter.limit('30 per hour')
def reset_token(token):
    user = User.verify_reset_token(token)
    if user is None:
        flash('That reset link is invalid or has expired.', 'warning')
        return redirect(url_for('users.reset_request'))

    form = ResetPasswordForm()
    if form.validate_on_submit():
        hashed_pw = bcrypt.generate_password_hash(form.password.data).decode('utf-8')
        user.password = hashed_pw
        # The link was sent to their address, so using it confirms the address too.
        if not user.is_verified:
            user.email_verified_at = datetime.utcnow()
            from garagesystem import vouchers
            vouchers.hand_over(user)
        from garagesystem.api import sign_out_everywhere
        sign_out_everywhere(user)       # a phone signed in with the old password is signed out
        db.session.commit()
        send_password_changed_email(user)
        # Drop the current session so the new password takes effect immediately
        # and any other active session (e.g. the one that made this reset feel necessary) is cleared.
        logout_user()
        flash('Your password has been updated. You can now log in.', 'success')
        return redirect(url_for('users.login'))

    return render_template('users/reset_password.html', title='Reset Password', form=form)


# ── Your own account ────────────────────────────────────────

def _account_page(password_form=None, delete_form=None, name_form=None, status=200):
    garage = current_garage()
    own = current_user.own_garage or garage
    if name_form is None:
        name_form = NameForm(prefix='nm', first_name=current_user.first_name, last_name=current_user.last_name)
    return render_template(
        'users/account.html', title='Account', garage=garage, plan=tiers.of(garage), name_form=name_form,
        password_form=password_form or ChangePasswordForm(prefix='pw'),
        delete_form=delete_form or DeleteAccountForm(prefix='del'),
        blocker=deletion_blocker(current_user), purchases=payments.purchases_of(current_user),
        membership=memberships.summary(garage), owner=sharing.owns(current_user, garage),
        can_invite=sharing.can_invite(current_user, garage), invites=sharing.waiting(garage),
        sole_member=len(own.members) == 1, car_count=len(own.cars),
    ), status


@users.route('/account')
@login_required
def account():
    return _account_page()


@users.route('/account/name', methods=['POST'])
@login_required
def change_name():
    form = NameForm(prefix='nm')
    if form.validate_on_submit():
        current_user.first_name = form.first_name.data.strip()
        current_user.last_name = form.last_name.data.strip()
        db.session.commit()
        flash('Name saved.', 'success')
        return redirect(url_for('users.account'))
    return _account_page(name_form=form, status=400)


@users.route('/account/password', methods=['POST'])
@login_required
@limiter.limit('10 per hour')
def change_password():
    form = ChangePasswordForm(prefix='pw')
    if form.validate_on_submit():
        if not _password_matches(current_user, form.current_password.data):
            form.current_password.errors.append('That isn\'t your current password.')
        else:
            current_user.password = bcrypt.generate_password_hash(form.password.data).decode('utf-8')
            from garagesystem.api import sign_out_everywhere
            sign_out_everywhere(current_user)
            db.session.commit()
            send_password_changed_email(current_user)
            flash('Password changed.', 'success')
            return redirect(url_for('users.account'))
    return _account_page(password_form=form, status=400)


@users.route('/account/export', methods=['POST'])
@login_required
@limiter.limit('10 per hour')
def export_account():
    """Everything held for this person, as a zip."""
    filename = f'{current_app.config.get("APP_NAME", "garage").lower().replace(" ", "-")}-data-{datetime.utcnow():%Y%m%d}.zip'
    response = send_file(export_zip(current_user), mimetype='application/zip', as_attachment=True,
                         download_name=filename, max_age=0)
    response.headers['Cache-Control'] = 'private, no-store'
    return response


@users.route('/account/delete', methods=['POST'])
@login_required
@limiter.limit('10 per hour')
def delete_account_route():
    form = DeleteAccountForm(prefix='del')
    blocker = deletion_blocker(current_user)
    if blocker:
        flash(blocker, 'warning')
        return redirect(url_for('users.account'))
    if form.validate_on_submit():
        if not _password_matches(current_user, form.password.data):
            form.password.errors.append('That isn\'t your password.')
        else:
            user = db.session.get(User, current_user.id)
            # A garage that goes with the account stops being paid for.
            try:
                for membership in user.memberships:
                    # Theirs to pay for, so it stops with them even if the garage lives on with someone else.
                    if membership.role == 'owner':
                        memberships.cancel_now(membership.garage)
            except payments.PaymentError as e:
                current_app.logger.error(f'account deletion: membership not cancelled: {e}')
                flash("We couldn't cancel your membership just now, so nothing has been deleted. Try again in a minute.", 'danger')
                return redirect(url_for('users.account'))
            logout_user()
            delete_account(user)
            flash('Your account and its data have been deleted.', 'success')
            return redirect(url_for('users.login'))
    return _account_page(delete_form=form, status=400)


@users.route('/account/phones/<int:device_id>/sign-out', methods=['POST'])
@login_required
def sign_phone_out(device_id):
    """Take the app's key away from one phone (garagesystem/api)."""
    from garagesystem.models import Device
    device = Device.query.filter_by(id=device_id, user_id=current_user.id).first_or_404()
    db.session.delete(device)
    db.session.commit()
    flash(f'{device.name or "That phone"} is signed out.', 'success')
    return redirect(url_for('users.account'))


@users.route('/account/units', methods=['POST'])
@login_required
def set_units():
    """Kilometres or miles, L/100 km or mpg."""
    if units.choose(current_user, request.form.get('distance'), request.form.get('economy')):
        flash('Pick one of the units listed.', 'warning')
    else:
        db.session.commit()
        flash('Units saved.', 'success')
    return redirect(url_for('users.account'))


# ── Reminder emails ─────────────────────────────────────────

@users.route('/account/reminders', methods=['POST'])
@login_required
def set_reminders():
    current_user.reminder_emails = request.form.get('reminder_emails') == 'on'
    db.session.commit()
    flash('Reminder emails are on.' if current_user.reminder_emails else 'Reminder emails are off.', 'success')
    return redirect(url_for('users.account'))


@users.route('/reminders/off/<token>', methods=['GET', 'POST'])
@limiter.limit('30 per hour')
def unsubscribe_reminders(token):
    """The link at the bottom of every reminder email. Works without logging
    in. Opening it only asks; the button does it, so a mail scanner following
    the link doesn't unsubscribe anyone."""
    user = user_from_unsubscribe_token(token)
    if user is None:
        return render_template('users/unsubscribe.html', title='Reminder emails', state='invalid'), 404
    if request.method == 'POST':
        user.reminder_emails = False
        db.session.commit()
        return render_template('users/unsubscribe.html', title='Reminder emails', state='done')
    return render_template('users/unsubscribe.html', title='Reminder emails',
                           state='ask' if user.reminder_emails else 'done')
