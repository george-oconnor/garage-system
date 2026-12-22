from datetime import datetime

from flask import Blueprint, current_app, render_template, request, redirect, url_for, flash
from flask_login import login_user, logout_user, login_required, current_user

from garagesystem import db, bcrypt, limiter
from garagesystem.models import User
from garagesystem.tenancy import create_user_with_garage
from garagesystem.users.forms import LoginForm, RegisterForm, RequestResetForm, ResetPasswordForm
from garagesystem.users.utils import (
    registration_open, safe_next, send_already_registered_email, send_password_reset_email,
    send_verification_email, turnstile_enabled, turnstile_passed,
)

users = Blueprint('users', __name__)

# A hash to check against when the account doesn't exist, so a wrong username
# takes as long to refuse as a wrong password.
_DUMMY_HASH = None


def _find_user(identifier):
    """By email if it looks like one, otherwise by username. Case-insensitive."""
    identifier = (identifier or '').strip().lower()
    if not identifier:
        return None
    column = User.email if '@' in identifier else User.username
    return User.query.filter(db.func.lower(column) == identifier).first()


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
    return 'login:' + (request.form.get('username') or '').strip().lower()[:120]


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
        user = _find_user(form.username.data)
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
            return redirect(safe_next(request.args.get('next'), url_for('main.home')))
        flash('Invalid username or password.', 'danger')

    return render_template('users/login.html', title='Login', form=form, registration_open=registration_open())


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
        if use_turnstile and not turnstile_passed():
            flash('We couldn\'t confirm you\'re not a robot. Please try again.', 'danger')
        else:
            email = form.email.data.strip().lower()
            existing = User.query.filter(db.func.lower(User.email) == email).first()
            if first_account:
                hashed_pw = bcrypt.generate_password_hash(form.password.data).decode('utf-8')
                create_user_with_garage(form.username.data.strip(), email, hashed_pw, is_admin=True, verified=True)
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
                user = create_user_with_garage(form.username.data.strip(), email, hashed_pw)
                db.session.flush()
                send_verification_email(user)
                db.session.commit()
            return render_template('users/check_email.html', title='Check your email', email=email)

    return render_template(
        'users/register.html', title='Create Account', form=form, first_account=first_account,
        turnstile_site_key=current_app.config['TURNSTILE_SITE_KEY'] if use_turnstile else None,
    )


@users.route('/verify/<token>')
@limiter.limit('30 per hour')
def verify_email(token):
    user = User.verify_verification_token(token)
    if user is None:
        flash('That confirmation link is invalid or has expired. Log in to be sent a new one.', 'warning')
        return redirect(url_for('users.login'))
    if not user.is_verified:
        user.email_verified_at = datetime.utcnow()
        db.session.commit()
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
        db.session.commit()
        # Drop the current session so the new password takes effect immediately
        # and any other active session (e.g. the one that made this reset feel necessary) is cleared.
        logout_user()
        flash('Your password has been updated. You can now log in.', 'success')
        return redirect(url_for('users.login'))

    return render_template('users/reset_password.html', title='Reset Password', form=form)
