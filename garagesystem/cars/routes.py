from flask import Blueprint, current_app, render_template, redirect, url_for, flash, session, abort, request
from flask_login import login_required, current_user
from datetime import datetime, date

from garagesystem import db, limiter, payments, tiers, units, uploads
from garagesystem.models import Car, CarReport, MileageLog, MaintenanceSchedule
from garagesystem.cars import cartell, certs, check_slides, norecord, past, photos, plan, reports, welcome
from garagesystem.cars import vin as vins
from garagesystem.tenancy import (all_cars_query, cars_query, current_garage, garage_id, get_car_or_404,
                                  get_mileage_log_or_404, watched_query)
from garagesystem.cars.facts import car_facts
from garagesystem.cars.tax import motor_tax_estimate, RATES_AS_OF
from garagesystem.cars.status import status_tiles, tidy_caps
from garagesystem.cars.lookup import (allowance, lookup_vehicle, lookup_vin, lookups_remaining, provider_configured,
                                       vin_lookup_available)
from garagesystem.cars.forms import PlateSearchForm, AddCarForm, EditCarForm, AddMileageForm
from garagesystem.cars.utils import (
    parse_irish_plate, normalize_fuel_type, normalize_transmission,
    fetch_car_image, convert_mileage_to_km, estimate_mileage_at_date, compute_car_insights,
    schedule_item_status, change_reading, first_reading,
)
from garagesystem.upkeep.forms import FuelLogForm, ScheduleForm, SCHEDULE_PRESETS
from garagesystem.upkeep import history as pdf_history

cars = Blueprint('cars', __name__)
# For the car and report pages: names stored in capitals, and dates, in ordinary words.
cars.add_app_template_global(tidy_caps, 'nice')
cars.add_app_template_global(reports.day_text, 'day_text')
cars.add_app_template_global(reports.recorded_readings, 'recorded_readings')

SERVICE_DEFAULT_KM = 10000
SERVICE_DEFAULT_MONTHS = 12


def _sync_purchase_mileage_log(car):
    """Keep the auto-created 'Mileage at purchase' MileageLog in sync with the
    car's purchase_date/purchase_mileage, mirroring how a service event's
    mileage log stays in sync via source_event_id (see events._sync_mileage_log).
    """
    linked = MileageLog.query.filter_by(car_id=car.id, is_purchase_mileage=True).first()

    if car.purchase_date is None or car.purchase_mileage is None:
        if linked:
            db.session.delete(linked)
        return

    if linked:
        linked.date = car.purchase_date
        linked.mileage = car.purchase_mileage
        return

    # Adopt a matching unlinked log rather than creating a duplicate entry.
    existing = MileageLog.query.filter_by(
        car_id=car.id,
        date=car.purchase_date,
        mileage=car.purchase_mileage,
        source_event_id=None,
        is_purchase_mileage=False,
    ).first()
    if existing:
        existing.is_purchase_mileage = True
        existing.notes = 'Mileage at purchase'
        return

    db.session.add(MileageLog(
        car_id=car.id,
        mileage=car.purchase_mileage,
        date=car.purchase_date,
        notes='Mileage at purchase',
        is_purchase_mileage=True,
    ))


def _result_href(insights):
    """The edit page of a test logged without a result, if the car has one."""
    waiting = (insights.get('nct') or {}).get('awaiting_result')
    return url_for('events.edit_event', event_id=waiting['event_id']) if waiting else None


def garage_overview(all_cars):
    """Each car with its four statuses (test, tax, service, insurance), as
    on its own page, and how many of them are overdue or due soon."""
    garage = []
    shut = tiers.locked_ids(current_garage())
    for car in all_cars:
        if car.id in shut:
            garage.append({'car': car, 'tiles': [], 'jobs': 0, 'attention': 0, 'locked': True})
            continue
        check = reports.check_summary(car)
        insights = compute_car_insights(car)
        tiles = status_tiles(car, insights, car_facts(car), url_for('events.add_event', car_id=car.id),
                             check_tax=check['tax_expiry'] if check else None, result_href=_result_href(insights))
        garage.append({'car': car, 'locked': False, 'tiles': tiles, 'jobs': len(car.open_tasks),
                       'attention': sum(t['tone'] in ('bad', 'soon') for t in tiles)})
    return garage


@cars.route('/attention')
@login_required
def attention():
    """Everything overdue or due soon, across the garage: the same things the
    garage page counts, most pressing car first."""
    garage = [g for g in garage_overview(cars_query().order_by(Car.date_added.desc()).all()) if g['attention']]
    for g in garage:
        g['due'] = [t for t in g['tiles'] if t['tone'] in ('bad', 'soon')]
        g['due'].sort(key=lambda t: t['tone'] != 'bad')
    garage.sort(key=lambda g: (-sum(t['tone'] == 'bad' for t in g['due']), -g['attention']))
    return render_template('cars/attention.html', title='Needs Attention', garage=garage,
                           total=sum(g['attention'] for g in garage))


@cars.route('/cars')
@login_required
def cars_list():
    all_cars = cars_query().order_by(Car.date_added.desc()).all()
    garage = garage_overview(all_cars)
    totals = {'attention': sum(g['attention'] for g in garage), 'jobs': sum(g['jobs'] for g in garage),
              'spent': sum(g['car'].total_service_spend for g in garage if not g['locked']),
              'km': sum(g['car'].latest_mileage or 0 for g in garage if not g['locked'])}
    from garagesystem import checks
    return render_template('cars/cars_list.html', title='Your Garage', cars=all_cars, garage=garage, totals=totals,
                           today=date.today(), watched=watched_query().order_by(Car.date_added.desc()).all(),
                           can_check=checks.open_to(current_user))


def now_theirs(car):
    """A car they were looking at becomes one of the garage's own, with the
    service every car's schedule starts with. The caller has checked there is
    room for it, and commits."""
    car.watching = False
    if not car.schedule_items:
        db.session.add(MaintenanceSchedule(car_id=car.id, name='Service', interval_km=SERVICE_DEFAULT_KM,
                                           interval_months=SERVICE_DEFAULT_MONTHS, is_service=True))


@cars.route('/cars/<int:car_id>/bought', methods=['POST'])
@login_required
def bought_car(car_id):
    """A car they were looking at is now theirs: move it into the garage."""
    car = get_car_or_404(car_id)
    if car.watching:
        if not tiers.room_for_a_car():
            return tiers.needs_upgrade('car')
        now_theirs(car)
        db.session.commit()
        flash(f'{car.registration} is in your garage.', 'success')
    return redirect(url_for('cars.view_car', car_id=car.id))


@cars.route('/cars/new', methods=['GET', 'POST'])
@login_required
def add_car_step1():
    if not tiers.room_for_a_car():
        return tiers.needs_upgrade('car')
    form = PlateSearchForm()
    if form.validate_on_submit():
        reg = form.registration.data.upper().strip()
        # A VIN in the box: the car is named from that, and its plate is
        # typed on the next page. Nothing of the answer is kept on the car as
        # the register's record, since it isn't one.
        by_vin = vins.looks_like(reg) and vin_lookup_available()

        parsed = {} if by_vin else parse_irish_plate(reg)
        result = lookup_vin(reg, current_user, garage_id()) if by_vin else lookup_vehicle(reg, current_user, garage_id())
        api_data, api_error, api_raw = result.data, result.error, None if by_vin else result.raw
        if by_vin:
            reg, api_data = '', {**(api_data or {}), 'vin': vins.tidy(form.registration.data)}

        # Normalise year to int or None
        year_raw = (api_data or {}).get('year') or parsed.get('year')
        try:
            year = int(year_raw) if year_raw else None
        except (ValueError, TypeError):
            year = None

        prefill = {
            'registration': reg,
            'year': year,
            'parsed': parsed.get('parsed', False),
            'parsed_year_display': parsed.get('year_display', ''),
            'parsed_county': parsed.get('county', ''),
            'lookup_success': False,
            'lookup_description': '',
            'lookup_error': api_error or '',
            'lookup_data': api_raw or '',
        }

        prefill['by_vin'] = by_vin
        if api_data:
            prefill.update({
                'make': api_data.get('make', ''),
                'model': api_data.get('model', ''),
                'variant': api_data.get('variant', ''),
                'color': api_data.get('colour', ''),
                'fuel_type': normalize_fuel_type(api_data.get('fuel_type', '')),
                'engine_size': api_data.get('engine_size', ''),
                'transmission': normalize_transmission(api_data.get('transmission', '')),
                'vin': api_data.get('vin', ''),
                'lookup_success': bool(api_data.get('make')),
                'lookup_description': api_data.get('description', ''),
            })

        session['new_car_prefill'] = prefill
        return redirect(url_for('cars.add_car_details'))

    return render_template('cars/add_car_step1.html', title='Add Car', form=form,
                           lookup_available=provider_configured(), vin_available=vin_lookup_available(),
                           lookups_left=lookups_remaining(current_user), lookup_allowance=allowance(current_user)[0],
                           lookup_for_life=allowance(current_user)[1] is None,
                           more_lookups=tiers.more_lookups(current_garage()))


@cars.route('/cars/new/details', methods=['GET', 'POST'])
@login_required
def add_car_details():
    prefill = session.get('new_car_prefill')
    if not prefill:
        return redirect(url_for('cars.add_car_step1'))
    if not tiers.room_for_a_car():
        return tiers.needs_upgrade('car')

    # On GET: pre-populate form from session data; on POST: uses request.form
    form = AddCarForm(data=prefill)

    if form.validate_on_submit():
        picture = photos.first_picture(form.make.data.strip(), photos.sized(form.model.data, form.variant.data), form.year.data, form.color.data,
                                       body=photos.body_in(prefill.get('lookup_data')))
        car = Car(
            garage_id=garage_id(),
            registration=form.registration.data.upper().strip(),
            make=form.make.data.strip(),
            model=form.model.data.strip(),
            variant=form.variant.data.strip() if form.variant.data else None,
            year=form.year.data,
            color=form.color.data or None,
            vin=form.vin.data.upper().strip() if form.vin.data else None,
            engine_size=form.engine_size.data or None,
            fuel_type=form.fuel_type.data or None,
            transmission=form.transmission.data or None,
            current_mileage=convert_mileage_to_km(form.current_mileage.data, form.current_mileage_unit.data),
            purchase_date=form.purchase_date.data,
            purchase_price=form.purchase_price.data,
            purchase_mileage=convert_mileage_to_km(form.purchase_mileage.data, form.purchase_mileage_unit.data),
            notes=form.notes.data or None,
            lookup_data=prefill.get('lookup_data') or None,
            image_url=picture, image_until=photos.until_of(picture),
        )
        db.session.add(car)
        db.session.flush()  # assign car.id before creating related rows
        _sync_purchase_mileage_log(car)
        first_reading(car, car.current_mileage)
        # Every car's schedule starts with its regular service, at a common
        # manufacturer-agnostic interval the owner can then adjust.
        db.session.add(MaintenanceSchedule(car_id=car.id, name='Service', interval_km=SERVICE_DEFAULT_KM,
                                           interval_months=SERVICE_DEFAULT_MONTHS, is_service=True))
        db.session.commit()
        session.pop('new_car_prefill', None)
        flash(f'{car.registration} added successfully.', 'success')
        return redirect(url_for('cars.view_car', car_id=car.id))

    return render_template('cars/add_car.html', title='Add Car', form=form, prefill=prefill)


@cars.route('/cars/<int:car_id>')
@login_required
def view_car(car_id):
    car = get_car_or_404(car_id)
    if tiers.locked(car):
        from garagesystem import sharing
        owner = sharing.owns(current_user, car.garage)
        return render_template(
            'cars/locked.html', title=str(car), car=car, why=tiers.locked_words(car), hidden=tiers.hidden(car),
            swappable=tiers.swappable(car.garage) if owner else [],
            my_reports=[(r, reports.KINDS[r.kind]) for r in car.reports if r.kind in reports.KINDS and r.status == 'ready'])
    mileage_form = AddMileageForm()

    # For events with no logged mileage, estimate one for the chart only (never
    # persisted) by interpolating between known mileage readings around its date.
    anchors = [(log.date, log.mileage) for log in car.mileage_logs]
    event_mileages = {}
    for event in car.service_events:
        if event.mileage_at_event:
            event_mileages[event.id] = (event.mileage_at_event, False)
        else:
            estimated = estimate_mileage_at_date(anchors, event.date)
            if estimated is not None:
                event_mileages[event.id] = (estimated, True)

    insights = compute_car_insights(car)
    facts = car_facts(car)
    schedule = [(item, schedule_item_status(item, car, insights['annual_mileage'])) for item in car.schedule_items]
    status_rank = {'overdue': 0, 'due_soon': 1, 'ok': 2, 'unknown': 3}
    schedule.sort(key=lambda r: (status_rank[r[1]['status']], not r[0].is_service,
                                 r[1]['due_date'] or date.max, r[0].name))
    have = {i.name.lower() for i in car.schedule_items}

    # Reminder cards are raised on page view, so the car page lists the same
    # cards the whiteboard would show.
    from garagesystem.board.utils import sync_auto_tasks, task_urgency, sort_open_tasks
    sync_auto_tasks()
    task_urgencies = {t.id: task_urgency(t) for t in car.open_tasks}

    check = reports.check_summary(car)
    if check:
        cartell.ensure_page(check['report'])
    waiting = certs.awaiting_certificate(car)
    worth = reports.worth(car)
    tax_estimate = motor_tax_estimate(car, facts)
    build = reports.latest(car, 'build_sheet')
    since_bought = (car.latest_mileage - car.purchase_mileage
                    if car.latest_mileage and car.purchase_mileage else None)

    return render_template(
        'cars/view_car.html', title=str(car), car=car, mileage_form=mileage_form,
        event_mileages=event_mileages, insights=insights, facts=facts,
        tax_estimate=tax_estimate, tax_rates_as_of=RATES_AS_OF,
        tiles=status_tiles(car, insights, facts, url_for('events.add_event', car_id=car.id),
                           tax_estimate=tax_estimate, check_tax=check['tax_expiry'] if check else None,
                           tax_cost=check['tax_annual'] if check else None,
                           certificate_href=url_for('events.view_event', event_id=waiting.id, _anchor='certificate')
                           if waiting else None, result_href=_result_href(insights)),
        check=check, worth=worth, today=date.today(),
        past=past.past_life(car, check['report'], worth) if check else None,
        life=past.life_chart(check['report'], [
            (log.date, log.mileage, 'Test certificate' if log.certificate_event_id else 'Your reading')
            for log in car.mileage_logs]) if check else None,
        tech=past.technical(check['report']) if check else [],
        equipment=past.equipment(check['report']) if check else [],
        check_details=past.details_of(check['report']) if check else {},
        my_reports=[(r, reports.KINDS[r.kind], reports.headline(r)) for r in car.reports
                    if r.kind in reports.KINDS and r.status not in ('pending', 'failed')],
        earlier_points=reports.earlier_readings(car, car.records_start or date.today()),
        earlier_tests=past.earlier_tests(car) if not check else [],
        pdf_locked=not tiers.current().history_pdf,
        pdf_has_past=bool(check) or bool(past.earlier_tests(car)), pdf_reports=len(pdf_history.ready_reports(car)),
        past_years=reports.timeline_by_year(check['report']) if check else [],
        build=build if build is not None and build.status == 'ready' else None,
        built=reports.build_facts(build) if build is not None and build.status == 'ready' else None,
        build_left=reports.time_left(build) if build is not None else None,
        since_bought=since_bought if since_bought and since_bought > 0 else None,
        report_kinds=reports.on_offer(current_user, car),
        found=welcome.found(car), just_added=welcome.is_new(car), slides=[] if car.watching else welcome.slides(car),
        todo_types=welcome.EVENT_TYPES,
        report_offers=[reports.offer(car, k) for k in reports.on_offer(current_user, car)],
        report_latest={k: reports.latest(car, k) for k in reports.KINDS}, car_value=reports.latest_value(car),
        reports_pending=[r for r in car.reports if r.status == 'pending'],
        register_as_of=(reports.latest(car, 'refresh').date_added if reports.latest(car, 'refresh') else car.date_added),
        recheck_kind=next((k for k in reports.on_offer(current_user) if k.key == 'refresh'), None),
        schedule=schedule, plan=plan.schedule_view(car, insights, schedule, check_tax=check['tax_expiry'] if check else None),
        schedule_form=ScheduleForm(prefix='sched'),
        presets=[p for p in SCHEDULE_PRESETS if p[0].lower() not in have],
        fuel_form=FuelLogForm(), open_tasks=sort_open_tasks(car.open_tasks, task_urgencies),
        task_urgencies=task_urgencies,
    )


@cars.route('/cars/<int:car_id>/photo')
@login_required
def car_photo(car_id):
    """The car's uploaded photo."""
    car = get_car_or_404(car_id)
    return uploads.send_upload(car.garage_id, uploads.CAR_IMAGES, car.image_custom)


@cars.route('/cars/<int:car_id>/wrong-photo', methods=['POST'])
@login_required
def wrong_photo(car_id):
    """The stock photo on this car is the wrong car: it goes from the car
    at once and is noted for an administrator (cars/photos.py)."""
    from garagesystem.cars import photos
    car = get_car_or_404(car_id)
    photos.report_on(car, photos.member(current_user))
    return redirect(url_for('cars.view_car', car_id=car.id))


@cars.route('/cars/<int:car_id>/edit', methods=['GET', 'POST'])
@login_required
def edit_car(car_id):
    car = get_car_or_404(car_id)
    form = EditCarForm(obj=car)
    if request.method == 'GET':
        units.show_in(form.current_mileage, form.current_mileage_unit, car.current_mileage)
        units.show_in(form.purchase_mileage, form.purchase_mileage_unit, car.purchase_mileage)

    if form.validate_on_submit():
        new_reg = form.registration.data.upper().strip()
        # Check registration uniqueness excluding this car
        existing = all_cars_query().filter(
            Car.registration == new_reg,
            Car.id != car_id
        ).first()
        if existing:
            form.registration.errors.append('Another car already has this registration.')
        else:
            car.registration = new_reg
            car.make = form.make.data.strip()
            car.model = form.model.data.strip()
            car.variant = form.variant.data.strip() if form.variant.data else None
            car.year = form.year.data
            car.color = form.color.data or None
            car.vin = form.vin.data.upper().strip() if form.vin.data else None
            car.engine_size = form.engine_size.data or None
            car.fuel_type = form.fuel_type.data or None
            car.transmission = form.transmission.data or None
            change_reading(car, convert_mileage_to_km(form.current_mileage.data, form.current_mileage_unit.data, car.current_mileage))
            car.purchase_date = form.purchase_date.data
            car.purchase_price = form.purchase_price.data
            car.purchase_mileage = convert_mileage_to_km(form.purchase_mileage.data, form.purchase_mileage_unit.data, car.purchase_mileage)
            car.notes = form.notes.data or None
            _sync_purchase_mileage_log(car)
            # Handle custom image upload
            upload = form.image.data
            if upload and upload.filename:
                # The form has checked it's an image; the extension comes
                # from the file's content, not the name it was sent with.
                old = car.image_custom
                car.image_custom = uploads.save_upload(
                    upload, car.garage_id, uploads.CAR_IMAGES, f'car_{car.id}', uploads.image_extension(upload))
                uploads.delete_upload(car.garage_id, uploads.CAR_IMAGES, old)
            # Refresh auto image if make/model changed (only used as fallback)
            if car.make != form.make.data.strip() or car.model != form.model.data.strip() or not car.image_url:
                car.image_url = fetch_car_image(form.make.data.strip(), photos.sized(form.model.data, form.variant.data), form.year.data)
                car.image_until = None
            car.date_modified = datetime.utcnow()
            db.session.commit()
            flash('Car updated.', 'success')
            return redirect(url_for('cars.view_car', car_id=car.id))

    return render_template('cars/edit_car.html', title='Edit Car', form=form, car=car)


@cars.route('/cars/<int:car_id>/open', methods=['POST'])
@login_required
def open_car(car_id):
    """Open a car the plan doesn't cover, and lock one that is open in its place."""
    from garagesystem import sharing
    car = get_car_or_404(car_id)
    other = get_car_or_404(request.form.get('instead_of', type=int))
    if not sharing.owns(current_user, current_garage()):
        abort(403)
    if tiers.swap(car, other):
        flash(f'{car.registration} is open now, and {other.registration} is locked.', 'success')
    elif tiers.locked(car):
        flash("You've already chosen which car stays open.", 'warning')
    return redirect(url_for('cars.view_car', car_id=car.id))


@cars.route('/cars/<int:car_id>/delete', methods=['POST'])
@login_required
def delete_car(car_id):
    car = get_car_or_404(car_id)
    reg = car.registration
    owner = car.garage_id
    files = [(uploads.CAR_IMAGES, car.image_custom)]
    for event in car.service_events:
        files += [(uploads.INVOICES, event.invoice_filename), (uploads.NCT_CERTS, event.nct_cert_filename),
                  (uploads.NCT_CERTS, event.certificate_filename)]
    db.session.delete(car)
    db.session.commit()
    for kind, filename in files:
        uploads.delete_upload(owner, kind, filename)
    flash(f'{reg} deleted.', 'success')
    return redirect(url_for('cars.cars_list'))


@cars.route('/cars/<int:car_id>/mileage/add', methods=['POST'])
@login_required
def add_mileage(car_id):
    car = get_car_or_404(car_id)
    form = AddMileageForm()
    if form.validate_on_submit():
        mileage_km = convert_mileage_to_km(form.mileage.data, form.mileage_unit.data)
        log = MileageLog(
            car_id=car_id,
            mileage=mileage_km,
            date=form.date.data,
            notes=form.notes.data or None,
        )
        db.session.add(log)
        if car.current_mileage is None or mileage_km > car.current_mileage:
            car.current_mileage = mileage_km
        db.session.commit()
        flash(f'Mileage of {units.dist(mileage_km)} logged.', 'success')
    else:
        for field_errors in form.errors.values():
            for error in field_errors:
                flash(error, 'danger')
    # A report's order page asks for a first reading and wants the person back there.
    from garagesystem.users.utils import safe_next
    return redirect(safe_next(request.form.get('next'), url_for('cars.view_car', car_id=car_id)))


@cars.route('/cars/<int:car_id>/mileage/<int:log_id>/delete', methods=['POST'])
@login_required
def delete_mileage(car_id, log_id):
    log = get_mileage_log_or_404(car_id, log_id)
    db.session.delete(log)
    db.session.commit()
    flash('Mileage log entry deleted.', 'success')
    return redirect(url_for('cars.view_car', car_id=car_id))


# ── Paid reports ───────────────────────────────────────────────────────────

def _report_or_404(car, report_id):
    report = CarReport.query.filter_by(id=report_id, car_id=car.id).first()
    if report is None:
        abort(404)
    return report


@cars.route('/cars/<int:car_id>/reports/order/<kind>', methods=['GET', 'POST'])
@login_required
@limiter.limit('30 per hour', methods=['POST'])
def order_report(car_id, kind):
    """A page saying what the report is and what it costs; the button on it
    is what spends the money. A customer's button goes to Stripe to pay, and
    the report is ordered when they come back paid (shop.purchase_return).
    An administrator's orders it there and then on the site's own credit,
    or with ?card=1 pays like a customer, to try the checkout."""
    car = get_car_or_404(car_id)
    kind = reports.KINDS.get(kind)
    from garagesystem import vouchers
    voucher = vouchers.held(current_user, kind.key) if kind is not None else None
    if kind is None or (voucher is None and kind not in reports.on_offer(current_user)):
        abort(404)
    card_price = reports.customer_price(kind, current_garage()) if payments.open_to(current_user) and voucher is None else None
    by_card = card_price is not None and (not current_user.is_admin or request.values.get('card') == '1')
    problem = (norecord.not_offered(kind) if kind.key in norecord.kinds_for(car) else None) or reports.missing_for(car, kind)
    if request.method == 'POST' and not problem and by_card:
        if not request.form.get('agree'):
            flash('Tick the box to have it delivered straight away.', 'warning')
        else:
            purchase = payments.begin(car, kind, current_user, current_garage(), card_price)
            try:
                return redirect(payments.checkout(
                    purchase, kind, car, current_user,
                    return_url=url_for('shop.purchase_return', purchase_id=purchase.id, _external=True),
                    cancel_url=url_for('cars.order_report', car_id=car.id, kind=kind.key, _external=True,
                                       card=1 if current_user.is_admin else None)), code=303)
            except payments.PaymentError as e:
                current_app.logger.error(f'purchase {purchase.id}: {e}')
                flash("Card payment isn't working just now. Nothing was charged.", 'danger')
    elif request.method == 'POST' and not problem:
        if voucher is not None:
            report, error = vouchers.use(voucher, car, kind, current_user)
        else:
            annual_km = compute_car_insights(car).get('annual_mileage')
            report, error = reports.order(car, kind, current_user, annual_km=annual_km)
        if report is None:
            flash(error, 'danger')
            return redirect(url_for('cars.view_car', car_id=car.id))
        if report.status == 'failed':
            why = norecord.why(kind, kind.key in norecord.kinds_for(car))
            said = f' The supplier said: {report.error}' if current_user.is_admin else ''
            flash(f'{norecord.sorry(kind)}. {why}{said}', 'danger')
            return redirect(url_for('cars.view_car', car_id=car.id))
        if kind.key == 'refresh':
            flash('Car details refreshed from the register.', 'success')
        return redirect(url_for('cars.view_report', car_id=car.id, report_id=report.id))
    checkout_event = None
    if by_card and not problem:
        from garagesystem import analytics
        item = analytics.report_item(kind, card_price)
        analytics.viewed(item)
        checkout_event = analytics.checkout_event(item)
    saving = tiers.saving(current_garage()) if by_card else None
    plan_price = reports.price_on(kind, saving)
    return render_template('cars/report_order.html', title=kind.name, car=car, saving=saving, plan_price=plan_price, kind=kind, problem=problem,
                           needs_mileage=kind.needs_mileage and not car.latest_mileage, today=date.today(),
                           checkout_event=checkout_event,
                           offer=reports.offer(car, kind), previous=reports.latest(car, kind.key),
                           by_card=by_card, price=card_price if by_card else kind.cost_cents, free=voucher is not None,
                           try_card=card_price is not None and not by_card, test_card=payments.test_mode())


@cars.route('/cars/<int:car_id>/reports/<int:report_id>')
@login_required
def view_report(car_id, report_id):
    car = get_car_or_404(car_id)
    report = _report_or_404(car, report_id)
    kind = reports.KINDS.get(report.kind)
    if kind is None:
        abort(404)
    if report.status == 'pending' and reports.configured():
        # Somebody else in the garage may be the one looking: whoever ordered it still hears.
        reports.check_again(report, tell=report.user_id != current_user.id)
        if report.status == 'failed':
            bought = payments.report_failed(report)
            if bought is not None and bought.status == 'refunded':
                from garagesystem import analytics
                analytics.refunded(bought)
                flash(f'{norecord.sorry(kind)}. {norecord.why(kind, bought.none_held)} {norecord.money(bought)}', 'refund')
            else:
                flash(f'{norecord.sorry(kind)}. {norecord.why(kind, kind.key in norecord.kinds_for(car))}', 'warning')
    if report.status == 'failed':       # nothing in it to read
        return redirect(url_for('cars.view_car', car_id=car.id))
    is_check = report.kind == 'history_check' and report.status == 'ready'
    if is_check:
        cartell.ensure_page(report)
    worth = reports.worth(car) if is_check else None
    valuers = reports.valuers(car, report) if report.kind in ('valuation', 'forecast') and report.status == 'ready' else []
    return render_template(
        'cars/report.html', title=f'{kind.name}: {car}', car=car, report=report, kind=kind,
        result=report.result,
        value=reports.valuation_figures(report) if report.kind in ('valuation', 'forecast') else None,
        valuers=valuers, headline=reports.together(valuers), compared=reports.compared(valuers), euros=reports.euros,
        small_print=reports.small_print(valuers),
        schedule=reports.schedule_rows(report) if report.kind == 'schedule' else None,
        visits=reports.history_rows(report) if report.kind == 'dealer_history' else None,
        check=(report.result.get('report_details') or {}) if report.kind == 'history_check' else None,
        findings=reports.check_summary(car, report) if is_check else None,
        past=past.past_life(car, report, worth) if is_check else None,
        life=past.life_chart(report) if is_check else None,
        slides=check_slides.slides(car, report) if is_check else [], slides_new=check_slides.is_new(report),
        everything=past.everything(report) if is_check else [],
        register=reports.register_sections(report) if report.kind == 'refresh' else None,
        past_years=reports.timeline_by_year(report) if report.kind == 'history_check' else None,
        built=reports.build_facts(report) if report.kind == 'build_sheet' else None,
        time_left=reports.time_left(report), waiting=reports.waiting_words(report),
    )


@cars.route('/cars/<int:car_id>/reports/<int:report_id>/use', methods=['POST'])
@login_required
def use_report(car_id, report_id):
    """Add a schedule report's items to the car's schedule, or a dealer
    history's visits to its events."""
    car = get_car_or_404(car_id)
    report = _report_or_404(car, report_id)
    if report.status != 'ready':
        abort(404)
    if report.kind == 'schedule':
        added, changed = reports.import_schedule(car, report)
        said = [f'{added} item(s) added to the schedule' if added else 'No new schedule items to add']
        if changed:
            said.append("the regular service now follows the manufacturer's interval")
        flash(', and '.join(said) + '.', 'success')
    elif report.kind == 'dealer_history':
        added = reports.import_history(car, report)
        flash(f'{added} dealer service(s) added to the events.' if added
              else 'Nothing to add: those dates already have a service.', 'success' if added else 'info')
    else:
        abort(404)
    return redirect(url_for('cars.view_car', car_id=car.id))
