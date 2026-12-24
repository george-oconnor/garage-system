"""The people in a garage: inviting, joining, leaving, switching between
garages, and the garage's name (garagesystem/sharing.py)."""
from flask import Blueprint, abort, flash, redirect, render_template, request, session, url_for
from flask_login import current_user, login_required

from garagesystem import db, limiter, sharing
from garagesystem.models import GarageInvite, User
from garagesystem.tenancy import current_garage

people = Blueprint('people', __name__)


def _owned():
    """The current garage, for its owner only."""
    garage = current_garage()
    if not sharing.owns(current_user, garage):
        abort(403)
    return garage


def _back():
    return redirect(url_for('users.account', _anchor='garage'))


@people.route('/garage/name', methods=['POST'])
@login_required
def rename():
    garage = _owned()
    name = ' '.join(request.form.get('name', '').split())[:100]
    if name:
        garage.name = name
        db.session.commit()
    return _back()


@people.route('/garage/invite', methods=['POST'])
@login_required
@limiter.limit('10 per hour')
def invite():
    garage = _owned()
    if not sharing.can_invite(current_user, garage):
        return redirect(url_for('main.pricing'))
    made, problem = sharing.invite(garage, request.form.get('email'), current_user)
    flash(problem or f'Invitation sent to {made.email}.', 'warning' if problem else 'success')
    return _back()


@people.route('/garage/invite/<int:invite_id>/cancel', methods=['POST'])
@login_required
def cancel_invite(invite_id):
    garage = _owned()
    found = GarageInvite.query.filter_by(id=invite_id, garage_id=garage.id, accepted_at=None).first_or_404()
    db.session.delete(found)
    db.session.commit()
    return _back()


@people.route('/garage/people/<int:user_id>/remove', methods=['POST'])
@login_required
def remove(user_id):
    name = sharing.remove(_owned(), user_id)
    if name is None:
        abort(404)
    flash(f'{name} is no longer in this garage.', 'success')
    return _back()


@people.route('/garage/leave', methods=['POST'])
@login_required
def leave():
    garage = current_garage()
    if sharing.owns(current_user, garage) or sharing.remove(garage, current_user.id) is None:
        abort(404)
    flash(f'You have left {garage.name}.', 'success')
    return redirect(url_for('cars.cars_list'))


@people.route('/garage/switch/<int:garage_id>', methods=['POST'])
@login_required
def switch(garage_id):
    if not sharing.switch(db.session.get(User, current_user.id), garage_id):
        abort(404)
    return redirect(url_for('cars.cars_list'))


@people.route('/garage/join/<token>', methods=['GET', 'POST'])
@limiter.limit('60 per hour')
def join(token):
    """The link in an invitation. Someone not logged in is sent to log in or
    sign up and comes back here after; joining itself is a button, so that
    opening the link (or a mail scanner opening it) joins nothing."""
    found = sharing.find(token)
    if found is None:
        session.pop(sharing.SESSION_KEY, None)
        flash("That invitation has been used, cancelled or has run out. Ask for a new one.", 'warning')
        return redirect(url_for('cars.cars_list' if current_user.is_authenticated else 'main.index'))
    garage = found.garage
    if not current_user.is_authenticated:
        session[sharing.SESSION_KEY] = token
        return render_template('people/join.html', title='Join A Garage', garage=garage, invite=found,
                               has_account=User.query.filter_by(email=found.email).first() is not None)
    session.pop(sharing.SESSION_KEY, None)
    user = db.session.get(User, current_user.id)
    if sharing.membership(user, garage) is not None:
        sharing.switch(user, garage.id)
        return redirect(url_for('cars.cars_list'))
    if request.method == 'POST':
        sharing.accept(found, user)
        flash(f"You're in {garage.name}.", 'success')
        return redirect(url_for('cars.cars_list'))
    return render_template('people/join.html', title='Join A Garage', garage=garage, invite=found, has_account=True)
