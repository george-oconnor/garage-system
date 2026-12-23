import json
from datetime import date
import os
from flask import Blueprint, render_template, redirect, url_for, flash, request, current_app, abort
from flask_login import login_required, current_user
from garagesystem.models import Car, ServiceEvent, Task
from garagesystem.tenancy import cars_query, events_query, stock_query, tasks_query

main = Blueprint('main', __name__)


@main.route('/')
def index():
    """The front door: the dashboard if you're logged in, the public page if not."""
    if current_user.is_authenticated:
        return home()
    from garagesystem.users.utils import registration_open
    return render_template('landing.html', registration_open=registration_open())


@main.route('/home')
@login_required
def home():
    cars = cars_query().order_by(Car.date_added.desc()).all()
    recent_events = (
        events_query()
        .order_by(ServiceEvent.date.desc())
        .limit(8)
        .all()
    )
    from garagesystem.cars.routes import garage_overview
    garage = garage_overview(cars)
    total_spend = sum(c.total_service_spend for c in cars)
    total_events = sum(c.event_count for c in cars)

    from garagesystem.board.utils import sync_auto_tasks, task_urgency
    sync_auto_tasks()
    open_tasks = tasks_query().filter(Task.status.in_(('todo', 'parts', 'doing'))).all()
    urgency = {t.id: task_urgency(t) for t in open_tasks}
    # Most pressing first: overdue, then due soon, then whatever's in progress.
    rank = {'overdue': 0, 'soon': 1}
    pressing = sorted(open_tasks, key=lambda t: (rank.get(urgency[t.id], 2), t.status != 'doing',
                                                  t.due_date or date.max, t.position))[:5]
    board_summary = {
        'open': len(open_tasks),
        'overdue': sum(1 for u in urgency.values() if u == 'overdue'),
        'parts': sum(1 for t in open_tasks if t.status == 'parts'),
        'low_stock': sum(1 for s in stock_query().all() if s.is_low),
    }

    return render_template(
        'home.html',
        title='Dashboard',
        cars=cars, garage=garage, attention=sum(g['attention'] for g in garage), today=date.today(),
        recent_events=recent_events,
        total_spend=total_spend,
        total_events=total_events,
        board_summary=board_summary,
        pressing=pressing,
        urgency=urgency,
    )


def legal_details():
    """The facts the privacy policy and terms state, taken from how the site
    is actually configured so the pages can't drift from it."""
    from garagesystem.account import UNVERIFIED_ACCOUNT_DAYS
    from garagesystem.mail import _backend
    cfg = current_app.config
    return {
        'operator': cfg.get('LEGAL_OPERATOR') or f'the operator of {cfg.get("APP_NAME")}',
        'contact_email': cfg.get('LEGAL_CONTACT_EMAIL') or 'the address given on this site',
        'address': cfg.get('LEGAL_ADDRESS'),
        'hosting': cfg.get('LEGAL_HOSTING'),
        'updated': cfg.get('LEGAL_UPDATED'),
        'lookup_provider': {'vehicledataglobal': 'Vehicle Data Global',
                            'oneauto': 'One Auto API (oneautoapi.com) and its data supplier Cartell',
                            }.get(cfg.get('VEHICLE_LOOKUP_PROVIDER'), 'RegCheck (regcheck.org.uk)'),
        'email_provider': cfg.get('LEGAL_EMAIL_PROVIDER') or (
            'Microsoft' if _backend() == 'graph' else 'Our email delivery provider'),
        'sentry': bool(cfg.get('SENTRY_DSN')),
        'analytics': bool((cfg.get('GA_MEASUREMENT_ID') or '').strip()),
        'unverified_days': UNVERIFIED_ACCOUNT_DAYS,
        'lookup_days': max(int(cfg.get('VEHICLE_LOOKUP_CACHE_DAYS', 180)), 30),
    }


@main.route('/robots.txt')
def robots():
    """Search engines may index the public pages and nothing else."""
    from garagesystem.seo import robots_txt
    response = current_app.response_class(robots_txt(), mimetype='text/plain')
    # Cloudflare caches .txt files for hours by default, which left a stale
    # copy in front of crawlers after a change. Keep it to five minutes.
    response.headers['Cache-Control'] = 'public, max-age=300'
    return response


@main.route('/sitemap.xml')
def sitemap():
    from garagesystem.seo import sitemap_xml
    return current_app.response_class(sitemap_xml(), mimetype='application/xml')


@main.route('/privacy')
def privacy():
    return render_template('legal/privacy.html', title='Privacy Policy', legal=legal_details())


@main.route('/terms')
def terms():
    return render_template('legal/terms.html', title='Terms of Use', legal=legal_details())


@main.route('/settings', methods=['GET', 'POST'])
@login_required
def settings():
    # Site-wide configuration (the vehicle lookup API keys), not a garage's own.
    if not current_user.is_admin:
        abort(403)
    _instance_dir = os.path.join(os.path.dirname(current_app.root_path), 'instance')
    config_path = os.path.join(current_app.root_path, '..', 'instance', 'config.json')
    config_path = os.path.abspath(config_path)

    if request.method == 'POST':
        # Read existing config so we only overwrite the keys we manage here
        if os.path.exists(config_path):
            with open(config_path) as f:
                cfg = json.load(f)
        else:
            cfg = {}

        provider = request.form.get('vehicle_lookup_provider', 'regcheck')
        cfg['VEHICLE_LOOKUP_PROVIDER'] = provider
        cfg['VEHICLE_LOOKUP_USERNAME'] = request.form.get('vehicle_lookup_username', '').strip()
        cfg['VEHICLEDATAGLOBAL_API_KEY'] = request.form.get('vehicledataglobal_api_key', '').strip()
        cfg['VEHICLEDATAGLOBAL_ENDPOINT'] = request.form.get('vehicledataglobal_endpoint', '').strip() or 'https://ireland.vehicledataglobal.com/api/datapackage/VehicleData'
        cfg['VEHICLEDATAGLOBAL_PACKAGE'] = request.form.get('vehicledataglobal_package', 'VehicleAndMotTests').strip()

        with open(config_path, 'w') as f:
            json.dump(cfg, f, indent=4)

        # Update running app config immediately (takes effect without restart)
        current_app.config['VEHICLE_LOOKUP_PROVIDER'] = cfg['VEHICLE_LOOKUP_PROVIDER']
        current_app.config['VEHICLE_LOOKUP_USERNAME'] = cfg['VEHICLE_LOOKUP_USERNAME']
        current_app.config['VEHICLEDATAGLOBAL_API_KEY'] = cfg['VEHICLEDATAGLOBAL_API_KEY']
        current_app.config['VEHICLEDATAGLOBAL_ENDPOINT'] = cfg['VEHICLEDATAGLOBAL_ENDPOINT']
        current_app.config['VEHICLEDATAGLOBAL_PACKAGE'] = cfg['VEHICLEDATAGLOBAL_PACKAGE']

        flash('Settings saved.', 'success')
        return redirect(url_for('main.settings'))

    return render_template('settings.html', title='Settings')
