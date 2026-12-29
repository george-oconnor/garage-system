from garagesystem import db, login_manager
from flask_login import UserMixin
from datetime import datetime, date


@login_manager.user_loader
def load_user(user_id):
    return db.session.get(User, int(user_id))


def _in_app(what):
    """Whether what is being saved is being bought in the phone app's
    browser (garagesystem/inapp.py): asked when the row is made."""
    from garagesystem import inapp
    return getattr(inapp, what)()


class User(db.Model, UserMixin):
    id = db.Column(db.Integer, primary_key=True)
    # The email address is what people log in with; there is no username.
    email = db.Column(db.String(120), unique=True, nullable=False)
    # Blank on accounts created before names were asked for.
    first_name = db.Column(db.String(60), nullable=False, default='', server_default='')
    last_name = db.Column(db.String(60), nullable=False, default='', server_default='')
    password = db.Column(db.String(200), nullable=False)
    # Site administrator: may change site-wide settings (vehicle lookup keys).
    is_admin = db.Column(db.Boolean, nullable=False, default=False, server_default='0')
    # When the address was confirmed by its emailed link. Blank = not yet, and
    # the account can't log in until it is.
    email_verified_at = db.Column(db.DateTime, nullable=True)
    verification_sent_at = db.Column(db.DateTime, nullable=True)
    # When they ticked the terms and privacy policy box at sign-up.
    terms_accepted_at = db.Column(db.DateTime, nullable=True)
    # Email me when something comes due. Off = whiteboard and dashboard only.
    reminder_emails = db.Column(db.Boolean, nullable=False, default=True, server_default='1')
    # The other things they can be told of, each its own switch in the app
    # (NOTICES below): on their phones, and by email.
    reminder_push = db.Column(db.Boolean, nullable=False, default=True, server_default='1')
    report_push = db.Column(db.Boolean, nullable=False, default=True, server_default='1')
    gift_push = db.Column(db.Boolean, nullable=False, default=True, server_default='1')
    report_emails = db.Column(db.Boolean, nullable=False, default=True, server_default='1')
    # How they are shown distances and fuel economy: km or mi, l100 or mpg
    # (garagesystem/units.py). Everything is stored in km and L/100 km.
    distance_unit = db.Column(db.String(5), nullable=False, default='km', server_default='km')
    economy_unit = db.Column(db.String(5), nullable=False, default='l100', server_default='l100')
    # Paid plate lookups this account has ever made. The lookup records are
    # cleared after a while, and the free tier's allowance is for life.
    lookups_made = db.Column(db.Integer, nullable=False, default=0, server_default='0')
    # The garage they last switched to, when they are in more than one
    # (garagesystem/sharing.py). Blank means their own.
    current_garage_id = db.Column(db.Integer, nullable=True)
    date_added = db.Column(db.DateTime, nullable=False, default=datetime.utcnow)

    memberships = db.relationship(
        'GarageMember', backref='user', lazy=True,
        cascade='all, delete-orphan', order_by='GarageMember.id'
    )
    reminders_sent = db.relationship('ReminderSent', backref='user', lazy=True, cascade='all, delete-orphan')
    vouchers = db.relationship('ReportVoucher', backref='user', lazy=True, cascade='all, delete-orphan')
    devices = db.relationship('Device', backref='user', lazy=True, cascade='all, delete-orphan',
                              order_by='Device.id')

    # The switches as the app names them: how, about what, and the column it is.
    NOTICES = {'push': {'reminders': 'reminder_push', 'reports': 'report_push', 'gifts': 'gift_push'},
               'email': {'reminders': 'reminder_emails', 'reports': 'report_emails'}}

    def __repr__(self):
        return f'User({self.email})'

    @property
    def full_name(self):
        return f"{self.first_name or ''} {self.last_name or ''}".strip()

    @property
    def display_name(self):
        """What to call them: their first name, or failing that the part of
        their email address before the @."""
        return self.first_name or self.email.split('@')[0]

    @property
    def garage(self):
        """The garage this user is working in: their own, or one they were
        invited to and have switched to (garagesystem/sharing.py)."""
        from garagesystem import sharing
        return sharing.garage_of(self)

    @property
    def own_garage(self):
        """The garage that is theirs: the one made with the account."""
        return next((m.garage for m in self.memberships if m.role == 'owner'), None)

    @property
    def is_verified(self):
        return self.email_verified_at is not None

    def get_verification_token(self):
        from flask import current_app
        from itsdangerous import URLSafeTimedSerializer
        s = URLSafeTimedSerializer(current_app.config['SECRET_KEY'])
        # Tied to the address, so changing email invalidates old links.
        return s.dumps([self.id, self.email], salt='email-verify')

    @staticmethod
    def verify_verification_token(token, expires_sec=2 * 24 * 3600):
        from flask import current_app
        from itsdangerous import URLSafeTimedSerializer, BadSignature, SignatureExpired
        s = URLSafeTimedSerializer(current_app.config['SECRET_KEY'])
        try:
            user_id, email = s.loads(token, salt='email-verify', max_age=expires_sec)
        except (BadSignature, SignatureExpired, ValueError, TypeError):
            return None
        user = db.session.get(User, user_id)
        return user if user and user.email == email else None

    def get_reset_token(self, expires_sec=1800):
        from flask import current_app
        from itsdangerous import URLSafeTimedSerializer
        s = URLSafeTimedSerializer(current_app.config['SECRET_KEY'])
        return s.dumps(self.id, salt='password-reset')

    @staticmethod
    def verify_reset_token(token, expires_sec=1800):
        from flask import current_app
        from itsdangerous import URLSafeTimedSerializer, BadSignature, SignatureExpired
        s = URLSafeTimedSerializer(current_app.config['SECRET_KEY'])
        try:
            user_id = s.loads(token, salt='password-reset', max_age=expires_sec)
        except (BadSignature, SignatureExpired):
            return None
        return db.session.get(User, user_id)


class Garage(db.Model):
    """The unit that owns data: cars, the shelf and the whiteboard all belong
    to a garage, and users reach them through their membership of it. Anything
    hanging off a car (events, mileage, fuel, schedule) is owned through the car.

    Every query in a route must go through garagesystem.tenancy so that one
    garage can never see or change another's data."""
    id = db.Column(db.Integer, primary_key=True)
    name = db.Column(db.String(100), nullable=False)
    # 'free', 'few' or 'many': see garagesystem/tiers.py
    tier = db.Column(db.String(10), nullable=False, default='free', server_default='free')
    # A paid membership, as Stripe has it (garagesystem/memberships.py). All
    # blank for a free garage, and for one put on a tier by hand.
    stripe_customer_id = db.Column(db.String(64), nullable=True, index=True)
    stripe_subscription_id = db.Column(db.String(64), nullable=True, index=True)
    stripe_live = db.Column(db.Boolean, nullable=True)              # False: made with Stripe's test keys
    sub_status = db.Column(db.String(20), nullable=True)            # Stripe's word: active, past_due, ...
    sub_interval = db.Column(db.String(5), nullable=True)           # 'month' or 'year'
    sub_renews_at = db.Column(db.DateTime, nullable=True)           # end of the period paid for
    sub_ending = db.Column(db.Boolean, nullable=True)               # cancelled: stops at sub_renews_at
    # 'ios' while the membership is one that was started in the phone app:
    # each of its payments is owed Apple's commission (garagesystem/inapp.py).
    sub_channel = db.Column(db.String(10), nullable=True)
    sub_apple_token_id = db.Column(db.Integer, nullable=True)
    date_added = db.Column(db.DateTime, nullable=False, default=datetime.utcnow)

    members = db.relationship(
        'GarageMember', backref='garage', lazy=True,
        cascade='all, delete-orphan', order_by='GarageMember.id'
    )
    invites = db.relationship('GarageInvite', backref='garage', lazy=True, cascade='all, delete-orphan',
                              order_by='GarageInvite.id')
    cars = db.relationship('Car', backref='garage', lazy=True, cascade='all, delete-orphan')
    stock_items = db.relationship('StockItem', backref='garage', lazy=True, cascade='all, delete-orphan')
    tasks = db.relationship('Task', backref='garage', lazy=True, cascade='all, delete-orphan')
    no_records = db.relationship('NoRecord', lazy=True, cascade='all, delete-orphan')

    def __repr__(self):
        return f'Garage({self.name})'


GARAGE_ROLES = ('owner', 'member')


class GarageMember(db.Model):
    __table_args__ = (db.UniqueConstraint('garage_id', 'user_id'),)

    id = db.Column(db.Integer, primary_key=True)
    garage_id = db.Column(db.Integer, db.ForeignKey('garage.id'), nullable=False)
    user_id = db.Column(db.Integer, db.ForeignKey('user.id'), nullable=False, index=True)
    role = db.Column(db.String(20), nullable=False, default='member', server_default='member')
    date_added = db.Column(db.DateTime, nullable=False, default=datetime.utcnow)

    def __repr__(self):
        return f'GarageMember(garage={self.garage_id}, user={self.user_id}, {self.role})'


class GarageInvite(db.Model):
    """An invitation to share a garage, emailed as a link (garagesystem/sharing.py)."""
    id = db.Column(db.Integer, primary_key=True)
    garage_id = db.Column(db.Integer, db.ForeignKey('garage.id'), nullable=False, index=True)
    email = db.Column(db.String(120), nullable=False)
    token = db.Column(db.String(64), nullable=False, unique=True)
    invited_by = db.Column(db.Integer, db.ForeignKey('user.id', ondelete='SET NULL'), nullable=True)
    accepted_at = db.Column(db.DateTime, nullable=True)
    date_added = db.Column(db.DateTime, nullable=False, default=datetime.utcnow)

    inviter = db.relationship('User', foreign_keys=[invited_by])


class Car(db.Model):
    # Two garages may track the same car (it was sold on), so a registration
    # is only unique within a garage.
    __table_args__ = (db.UniqueConstraint('garage_id', 'registration'),)

    id = db.Column(db.Integer, primary_key=True)
    garage_id = db.Column(db.Integer, db.ForeignKey('garage.id'), nullable=False, index=True)
    registration = db.Column(db.String(20), nullable=False)
    make = db.Column(db.String(100), nullable=False)
    model = db.Column(db.String(100), nullable=False)
    variant = db.Column(db.String(200), nullable=True)   # full trim/variant description from lookup
    year = db.Column(db.Integer, nullable=True)
    color = db.Column(db.String(50), nullable=True)
    vin = db.Column(db.String(50), nullable=True)
    engine_size = db.Column(db.String(20), nullable=True)
    fuel_type = db.Column(db.String(20), nullable=True)
    transmission = db.Column(db.String(20), nullable=True)
    current_mileage = db.Column(db.Integer, nullable=True)
    purchase_date = db.Column(db.Date, nullable=True)
    purchase_price = db.Column(db.Float, nullable=True)
    purchase_mileage = db.Column(db.Integer, nullable=True)
    notes = db.Column(db.Text, nullable=True)
    lookup_data = db.Column(db.Text, nullable=True)      # raw JSON from vehicle lookup API
    image_url = db.Column(db.Text, nullable=True)        # a picture's address: Wikimedia Commons, or a stock photo
    # Set for a stock photo (garagesystem/cars/photos.py): its link may be
    # used until then and not after.
    image_until = db.Column(db.DateTime, nullable=True)
    image_custom = db.Column(db.String(200), nullable=True)  # user-uploaded image filename
    # A car the garage is only looking at (it had a History Check bought for it
    # before buying, garagesystem/checks.py). Not one of the garage's own cars:
    # it isn't counted, reminded about or put on the whiteboard.
    watching = db.Column(db.Boolean, nullable=False, default=False, server_default=db.false())
    # When the owner chose this car as one that stays open, in a garage with
    # more cars than its plan covers (tiers.locked_ids).
    opened_at = db.Column(db.DateTime, nullable=True)
    date_added = db.Column(db.DateTime, nullable=False, default=datetime.utcnow)
    date_modified = db.Column(db.DateTime, nullable=False, default=datetime.utcnow)

    @property
    def picture(self):
        """The picture to show when the owner hasn't uploaded one, or None.
        A stock photo past its time is never shown."""
        if self.image_until is not None and self.image_until <= datetime.utcnow():
            return None
        return self.image_url

    @property
    def stock_until(self):
        """The day a stock photo on show comes down, or None when the
        picture on show isn't one."""
        return self.image_until if self.image_until and not self.image_custom and self.picture else None

    mileage_logs = db.relationship(
        'MileageLog', backref='car', lazy=True,
        cascade='all, delete-orphan'
    )
    reports = db.relationship(
        'CarReport', backref='car', lazy=True,
        cascade='all, delete-orphan', order_by='CarReport.date_added.desc()'
    )
    service_events = db.relationship(
        'ServiceEvent', backref='car', lazy=True,
        cascade='all, delete-orphan'
    )
    fuel_logs = db.relationship(
        'FuelLog', backref='car', lazy=True,
        cascade='all, delete-orphan'
    )
    schedule_items = db.relationship(
        'MaintenanceSchedule', backref='car', lazy=True,
        cascade='all, delete-orphan', order_by='MaintenanceSchedule.name'
    )
    tasks = db.relationship(
        'Task', backref='car', lazy=True,
        cascade='all, delete-orphan'
    )

    def __repr__(self):
        return f'{self.registration} - {self.make} {self.model}'

    @property
    def ordered_events(self):
        return sorted(self.service_events, key=lambda e: e.date, reverse=True)

    @property
    def ordered_mileage(self):
        return sorted(self.mileage_logs, key=lambda l: l.date, reverse=True)

    @property
    def records_start(self):
        """The day the owner's own records begin: the day they bought the car,
        else their first reading that didn't come off a test certificate.
        Readings from before it belong to previous owners."""
        if self.purchase_date:
            return self.purchase_date
        return min((l.date for l in self.mileage_logs if l.certificate_event_id is None), default=None)

    @property
    def total_service_spend(self):
        return round(sum(e.total_cost for e in self.service_events), 2)

    @property
    def event_count(self):
        return len(self.service_events)

    @property
    def ordered_fuel_logs(self):
        return sorted(self.fuel_logs, key=lambda f: (f.date, f.mileage or 0), reverse=True)

    @property
    def total_fuel_spend(self):
        return round(sum(f.total_cost or 0 for f in self.fuel_logs), 2)

    @property
    def service_item(self):
        """The car's "Service" maintenance schedule item, which sets the service
        interval and drives Next Service Due (see MaintenanceSchedule.is_service)."""
        return next((i for i in self.schedule_items if i.is_service), None)

    @property
    def open_tasks(self):
        return [t for t in self.tasks if t.is_open]

    @property
    def latest_mileage(self):
        if self.mileage_logs:
            return max(l.mileage for l in self.mileage_logs)
        return self.current_mileage


class Purchase(db.Model):
    """One card payment for a report on a car (garagesystem/payments.py). The
    money is taken first; the report is ordered once Stripe confirms, and the
    payment is refunded if the report cannot be had. Kept when the car, the
    person or the garage goes: it is a record of money changing hands."""
    id = db.Column(db.Integer, primary_key=True)
    user_id = db.Column(db.Integer, db.ForeignKey('user.id', ondelete='SET NULL'), nullable=True, index=True)
    garage_id = db.Column(db.Integer, db.ForeignKey('garage.id', ondelete='SET NULL'), nullable=True, index=True)
    car_id = db.Column(db.Integer, db.ForeignKey('car.id', ondelete='SET NULL'), nullable=True)
    report_id = db.Column(db.Integer, db.ForeignKey('car_report.id', ondelete='SET NULL'), nullable=True, index=True)
    kind = db.Column(db.String(30), nullable=False)                 # a key of reports.KINDS
    amount_cents = db.Column(db.Integer, nullable=False)            # what the customer pays
    currency = db.Column(db.String(3), nullable=False, default='eur')
    # 'created' (sent to pay), 'paid' (taken, report being fetched), 'delivered',
    # 'refunded', 'refund_due' (a refund failed and is owed), 'expired' (never paid),
    # 'held' (paid by someone with no account yet; fetched when they have one)
    status = db.Column(db.String(12), nullable=False, default='created', index=True)
    live = db.Column(db.Boolean, nullable=False, default=False)     # False: paid with Stripe's test keys
    stripe_session_id = db.Column(db.String(255), nullable=True, unique=True)
    stripe_payment_intent = db.Column(db.String(255), nullable=True, index=True)
    error = db.Column(db.String(300), nullable=True)                # why it was refunded
    # Refunded because the provider has nothing for the car, rather than for a fault worth trying again after
    none_held = db.Column(db.Boolean, nullable=False, default=False, server_default=db.false())
    # A History Check for a car that is in nobody's garage yet (checks.py):
    # which car, at what mileage, and the key to collect it with.
    registration = db.Column(db.String(20), nullable=True)
    mileage = db.Column(db.Integer, nullable=True)                  # km, as advertised
    details = db.Column(db.Text, nullable=True)                     # the lookup the car is built from, as JSON
    email = db.Column(db.String(120), nullable=True, index=True)    # given to Stripe; where the link is sent
    token = db.Column(db.String(64), nullable=True, unique=True)
    agreed_at = db.Column(db.DateTime, nullable=True)               # when they asked for delivery at once
    date_added = db.Column(db.DateTime, nullable=False, default=datetime.utcnow, index=True)
    paid_at = db.Column(db.DateTime, nullable=True)
    done_at = db.Column(db.DateTime, nullable=True)                 # delivered or refunded
    fee_cents = db.Column(db.Integer, nullable=True)                # what Stripe kept; None until it is read
    # 'ios' when it was bought in the phone app, where Apple is owed a commission
    # and told of the sale against the buyer's AppleToken; blank for the website.
    channel = db.Column(db.String(10), nullable=True, index=True, default=lambda: _in_app('channel'))
    apple_token_id = db.Column(db.Integer, nullable=True, default=lambda: _in_app('token_id'))


class MembershipPayment(db.Model):
    """One payment Stripe took for a garage's membership, as Stripe has it
    (garagesystem/memberships.py reads them). Kept so the Finance page can
    count memberships as income; nothing else depends on it."""
    id = db.Column(db.Integer, primary_key=True)
    garage_id = db.Column(db.Integer, db.ForeignKey('garage.id', ondelete='SET NULL'), nullable=True, index=True)
    stripe_charge_id = db.Column(db.String(64), nullable=False, unique=True)
    amount_cents = db.Column(db.Integer, nullable=False)            # less anything refunded
    fee_cents = db.Column(db.Integer, nullable=True)                # what Stripe kept; None until it is known
    tier = db.Column(db.String(10), nullable=True)                  # the garage's tier when it was first seen
    subscription_id = db.Column(db.String(64), nullable=True)       # Stripe's subscription it was taken for
    channel = db.Column(db.String(10), nullable=True, index=True)   # 'ios': the membership was started in the app
    apple_token_id = db.Column(db.Integer, nullable=True)
    live = db.Column(db.Boolean, nullable=False, default=False)     # False: Stripe's test keys
    paid_at = db.Column(db.DateTime, nullable=False, index=True)
    date_added = db.Column(db.DateTime, nullable=False, default=datetime.utcnow)


class PlanFetch(db.Model):
    """One report the site fetched for a garage because its plan includes it
    (garagesystem/extras.py). Kept by garage and registration, not by car, so
    the count survives the car being deleted."""
    id = db.Column(db.Integer, primary_key=True)
    garage_id = db.Column(db.Integer, db.ForeignKey('garage.id'), nullable=False, index=True)
    registration = db.Column(db.String(20), nullable=False)
    kind = db.Column(db.String(30), nullable=False)
    status = db.Column(db.String(10), nullable=False, default='ready')     # as CarReport.status
    cost_cents = db.Column(db.Integer, nullable=False, default=0)
    date_added = db.Column(db.DateTime, nullable=False, default=datetime.utcnow, index=True)


class NoRecord(db.Model):
    """A report the provider has said it has nothing for, so this garage isn't
    offered it for that car again (garagesystem/cars/norecord.py)."""
    __table_args__ = (db.UniqueConstraint('garage_id', 'kind', 'asked_by', name='uq_no_record_once'),)

    id = db.Column(db.Integer, primary_key=True)
    garage_id = db.Column(db.Integer, db.ForeignKey('garage.id', ondelete='CASCADE'), nullable=False)
    kind = db.Column(db.String(30), nullable=False)                 # a key of reports.KINDS
    asked_by = db.Column(db.String(40), nullable=False)             # the plate or VIN it was asked with
    date_added = db.Column(db.DateTime, nullable=False, default=datetime.utcnow)


class CarReport(db.Model):
    """One paid report bought for a car from the data provider: a valuation,
    the manufacturer's service schedule, a history check and so on (the kinds
    are in garagesystem/cars/reports.py). The provider's answer is kept so the
    report can be read again without paying twice."""
    id = db.Column(db.Integer, primary_key=True)
    car_id = db.Column(db.Integer, db.ForeignKey('car.id'), nullable=False, index=True)
    user_id = db.Column(db.Integer, db.ForeignKey('user.id', ondelete='SET NULL'), nullable=True)
    kind = db.Column(db.String(30), nullable=False)
    provider = db.Column(db.String(30), nullable=False, default='oneauto')
    # 'ready', 'pending' (the provider is still preparing it), 'failed', or 'expired' (the answer
    # was held as long as its licence allows and has been wiped: reports.KEEP_HOURS)
    status = db.Column(db.String(10), nullable=False, default='ready')
    cost_cents = db.Column(db.Integer, nullable=False, default=0)   # what the provider charged us
    mileage = db.Column(db.Integer, nullable=True)                  # the car's mileage it was asked with
    error = db.Column(db.String(300), nullable=True)
    raw_response = db.Column(db.Text, nullable=True)
    # One finished in the background (garagesystem/collect.py): when it was last asked for, and
    # what is still to be sent to whoever ordered it: 'all', 'email' (their phone has been told) or nothing.
    asked_at = db.Column(db.DateTime, nullable=True)
    tell = db.Column(db.String(10), nullable=True, index=True)
    date_added = db.Column(db.DateTime, nullable=False, default=datetime.utcnow, index=True)

    @property
    def result(self):
        """The provider's answer as a dict; {} if there isn't one."""
        import json
        try:
            result = json.loads(self.raw_response or '').get('result')
        except (ValueError, AttributeError):
            return {}
        return result if isinstance(result, dict) else {}

    def __repr__(self):
        return f'CarReport({self.kind}, car={self.car_id}, {self.status})'


class MileageLog(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    car_id = db.Column(db.Integer, db.ForeignKey('car.id'), nullable=False)
    mileage = db.Column(db.Integer, nullable=False)
    date = db.Column(db.Date, nullable=False, default=date.today)
    notes = db.Column(db.String(300), nullable=True)
    # When this log was auto-created from a ServiceEvent, this points back to that event
    # so edits/deletes on the event stay in sync with the log.
    source_event_id = db.Column(
        db.Integer,
        db.ForeignKey('service_event.id', ondelete='SET NULL'),
        nullable=True,
    )
    # Marks the single auto-created log representing the car's purchase_mileage/
    # purchase_date, so it can be kept in sync the same way source_event_id keeps
    # an event's mileage log in sync.
    is_purchase_mileage = db.Column(db.Boolean, nullable=False, default=False, server_default='0')
    # When this log was auto-created from a FuelLog fill-up, this points back to it.
    source_fuel_id = db.Column(
        db.Integer,
        db.ForeignKey('fuel_log.id', ondelete='SET NULL'),
        nullable=True,
    )
    # Set when the reading was taken off an uploaded test certificate (see cars/certs.py),
    # which prints earlier tests' readings too.
    certificate_event_id = db.Column(
        db.Integer,
        db.ForeignKey('service_event.id', ondelete='SET NULL'),
        nullable=True,
    )
    date_added = db.Column(db.DateTime, nullable=False, default=datetime.utcnow)

    def __repr__(self):
        return f'MileageLog({self.mileage} on {self.date})'


class ServiceEvent(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    car_id = db.Column(db.Integer, db.ForeignKey('car.id'), nullable=False)
    title = db.Column(db.String(200), nullable=False)
    event_type = db.Column(db.String(50), nullable=False, default='Maintenance')
    date = db.Column(db.Date, nullable=False, default=date.today)
    mileage_at_event = db.Column(db.Integer, nullable=True)
    garage_name = db.Column(db.String(200), nullable=True)
    garage_address = db.Column(db.String(300), nullable=True)
    invoice_number = db.Column(db.String(100), nullable=True)
    notes = db.Column(db.Text, nullable=True)
    # Who did the work: 'Self' (owner did it) or 'ThirdParty' (a garage / provider)
    provider_type = db.Column(db.String(20), nullable=False, default='Self', server_default='Self')
    # Third-party only: uploaded invoice PDF and manually-entered total cost
    invoice_filename = db.Column(db.String(200), nullable=True)
    total_cost_override = db.Column(db.Float, nullable=True)
    # NCT-specific fields (only meaningful when event_type == 'NCT')
    nct_result = db.Column(db.String(10), nullable=True)          # 'Pass' or 'Fail'
    nct_cert_filename = db.Column(db.String(200), nullable=True)  # uploaded PDF filename
    # The certificate itself (PDF or photo) where it is a separate document: the commercial
    # test hands over a pass statement on the day and posts the certificate days later.
    certificate_filename = db.Column(db.String(200), nullable=True)
    # The uploaded test report turned out to hold the certificate too, so there is none to ask for.
    certificate_in_report = db.Column(db.Boolean, nullable=False, default=False, server_default=db.false())
    # Manual override for the next NCT due date (Pass results only) — takes
    # priority over the estimate derived from Irish NCT interval rules.
    nct_next_due = db.Column(db.Date, nullable=True)
    # Tax / Insurance only: the date the motor tax disc or insurance policy
    # paid for by this event runs out. Drives the renewal reminders.
    expiry_date = db.Column(db.Date, nullable=True)
    date_added = db.Column(db.DateTime, nullable=False, default=datetime.utcnow)
    date_modified = db.Column(db.DateTime, nullable=False, default=datetime.utcnow)

    line_items = db.relationship(
        'EventLineItem', backref='event', lazy=True,
        cascade='all, delete-orphan'
    )
    # Maintenance schedule items (timing belt, brake fluid, ...) this event
    # carried out. The latest linked event resets that item's due date.
    schedule_items = db.relationship(
        'MaintenanceSchedule', secondary='event_schedule_link',
        backref=db.backref('events', lazy=True), lazy=True,
    )

    @property
    def total_cost(self):
        # Third-party events use the invoice's total cost directly (no line items).
        if self.total_cost_override is not None:
            return round(self.total_cost_override, 2)
        return round(sum(item.total for item in self.line_items), 2)

    @property
    def uses_invoice(self):
        """True when this event's cost is captured via an uploaded invoice PDF."""
        return self.provider_type == 'ThirdParty' and bool(self.invoice_filename)

    @property
    def labour_cost(self):
        # Excludes shipping, which is broken out separately via shipping_cost.
        return round(sum(item.quantity * item.unit_cost for item in self.line_items if item.item_type == 'Labour'), 2)

    @property
    def parts_cost(self):
        # Excludes shipping, which is broken out separately via shipping_cost.
        return round(sum(item.quantity * item.unit_cost for item in self.line_items
                         if item.item_type in ('Parts', 'Consumables')), 2)

    @property
    def shipping_cost(self):
        return round(sum(item.shipping_cost for item in self.line_items), 2)

    def __repr__(self):
        return f'ServiceEvent({self.title} on {self.date})'


class EventLineItem(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    event_id = db.Column(db.Integer, db.ForeignKey('service_event.id'), nullable=False)
    description = db.Column(db.String(300), nullable=False)
    item_type = db.Column(db.String(50), nullable=False, default='Parts')
    part_number = db.Column(db.String(100), nullable=True)
    quantity = db.Column(db.Float, nullable=False, default=1.0)
    unit_cost = db.Column(db.Float, nullable=False, default=0.0)
    shipping_cost = db.Column(db.Float, nullable=False, default=0.0, server_default='0')
    # Set when this item was taken from the shelf: its quantity was deducted
    # from that stock item, and is returned if the line item is removed.
    stock_item_id = db.Column(
        db.Integer,
        db.ForeignKey('stock_item.id', ondelete='SET NULL'),
        nullable=True,
    )
    date_added = db.Column(db.DateTime, nullable=False, default=datetime.utcnow)

    stock_item = db.relationship('StockItem', lazy=True)

    @property
    def total(self):
        return round(self.quantity * self.unit_cost + self.shipping_cost, 2)

    def __repr__(self):
        return f'LineItem({self.description} x{self.quantity})'


event_schedule_link = db.Table(
    'event_schedule_link',
    db.Column('event_id', db.Integer, db.ForeignKey('service_event.id', ondelete='CASCADE'), primary_key=True),
    db.Column('schedule_id', db.Integer, db.ForeignKey('maintenance_schedule.id', ondelete='CASCADE'), primary_key=True),
)


class MaintenanceSchedule(db.Model):
    """A recurring maintenance item for one car, e.g. "Timing belt every
    100,000 km or 5 years". Either interval may be blank; whichever comes
    first sets the due date."""
    id = db.Column(db.Integer, primary_key=True)
    car_id = db.Column(db.Integer, db.ForeignKey('car.id'), nullable=False)
    name = db.Column(db.String(100), nullable=False)
    interval_km = db.Column(db.Integer, nullable=True)
    interval_months = db.Column(db.Integer, nullable=True)
    # When it was last done before it was tracked here. A linked event that is
    # more recent takes priority.
    last_done_date = db.Column(db.Date, nullable=True)
    last_done_mileage = db.Column(db.Integer, nullable=True)
    notes = db.Column(db.String(300), nullable=True)
    # The car's regular service. Every car has exactly one, created with the car.
    # Service events count towards it without being ticked, and its status is
    # what the Insights panel shows as Next Service Due.
    is_service = db.Column(db.Boolean, nullable=False, default=False, server_default='0')
    date_added = db.Column(db.DateTime, nullable=False, default=datetime.utcnow)

    def __repr__(self):
        return f'MaintenanceSchedule({self.name})'


class FuelLog(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    car_id = db.Column(db.Integer, db.ForeignKey('car.id'), nullable=False)
    date = db.Column(db.Date, nullable=False, default=date.today)
    mileage = db.Column(db.Integer, nullable=True)          # odometer, km
    litres = db.Column(db.Float, nullable=False)             # litres (kWh for EVs)
    total_cost = db.Column(db.Float, nullable=True)
    # Economy is measured full-tank to full-tank, so partial fills are summed
    # into the next full one.
    full_tank = db.Column(db.Boolean, nullable=False, default=True, server_default='1')
    station = db.Column(db.String(120), nullable=True)
    notes = db.Column(db.String(300), nullable=True)
    date_added = db.Column(db.DateTime, nullable=False, default=datetime.utcnow)

    @property
    def price_per_litre(self):
        if self.total_cost and self.litres:
            return round(self.total_cost / self.litres, 3)
        return None

    def __repr__(self):
        return f'FuelLog({self.litres}L on {self.date})'


class StockItem(db.Model):
    """Something on the garage shelf: oil, filters, bulbs, fluids."""
    id = db.Column(db.Integer, primary_key=True)
    garage_id = db.Column(db.Integer, db.ForeignKey('garage.id'), nullable=False, index=True)
    name = db.Column(db.String(200), nullable=False)
    category = db.Column(db.String(50), nullable=False, default='Other')
    part_number = db.Column(db.String(100), nullable=True)
    quantity = db.Column(db.Float, nullable=False, default=0, server_default='0')
    unit = db.Column(db.String(20), nullable=False, default='pcs', server_default='pcs')
    unit_cost = db.Column(db.Float, nullable=True)
    # At or below this quantity the item is "low" and a restock card goes on
    # the whiteboard.
    min_quantity = db.Column(db.Float, nullable=True)
    location = db.Column(db.String(100), nullable=True)
    fits = db.Column(db.String(200), nullable=True)     # e.g. "Golf, Octavia"
    notes = db.Column(db.String(300), nullable=True)
    # Bumped whenever the quantity goes up, so a new low-stock card can be
    # raised after the previous one was dealt with.
    last_restocked = db.Column(db.DateTime, nullable=True)
    date_added = db.Column(db.DateTime, nullable=False, default=datetime.utcnow)

    @property
    def is_low(self):
        return self.min_quantity is not None and self.quantity <= self.min_quantity

    def __repr__(self):
        return f'StockItem({self.name} x{self.quantity})'


class StockPhoto(db.Model):
    """A link to a stock photo of a model in a colour, issued by the image
    service (garagesystem/cars/photos.py). Kept for the seven days the link
    may be used, so cars alike share one. After that the link is blanked
    and the row kept, as a record of what was paid for. One an administrator
    calls the wrong car is blanked at once and marked, and the service is
    never asked for that picture again."""
    id = db.Column(db.Integer, primary_key=True)
    key = db.Column(db.String(200), nullable=False, index=True)      # make|model|year|colour, and the body when known
    url = db.Column(db.Text, nullable=False)
    issued_at = db.Column(db.DateTime, nullable=False, default=datetime.utcnow, index=True)
    image_id = db.Column(db.String(80), nullable=True)               # the service's id for the picture and view
    wrong = db.Column(db.Boolean, nullable=False, default=False, server_default=db.false())

    reports = db.relationship('StockPhotoReport', backref='photo', lazy=True, cascade='all, delete-orphan')


class ReportVoucher(db.Model):
    """One free report, given to a person by an administrator
    (garagesystem/vouchers.py). Unused until used_at is set."""
    id = db.Column(db.Integer, primary_key=True)
    user_id = db.Column(db.Integer, db.ForeignKey('user.id', ondelete='CASCADE'), nullable=False, index=True)
    kind = db.Column(db.String(30), nullable=False)                 # a key of reports.KINDS
    report_id = db.Column(db.Integer, db.ForeignKey('car_report.id', ondelete='SET NULL'), nullable=True, index=True)
    used_at = db.Column(db.DateTime, nullable=True)
    date_added = db.Column(db.DateTime, nullable=False, default=datetime.utcnow)


class ReportGift(db.Model):
    """A free report set aside for an email address with no account yet. It
    becomes a ReportVoucher, and this row goes, when someone signs up with
    the address and confirms it (vouchers.hand_over)."""
    __table_args__ = (db.UniqueConstraint('email', 'kind', name='uq_report_gift_once'),)

    id = db.Column(db.Integer, primary_key=True)
    email = db.Column(db.String(120), nullable=False)               # in lower case
    kind = db.Column(db.String(30), nullable=False)                 # a key of reports.KINDS
    date_added = db.Column(db.DateTime, nullable=False, default=datetime.utcnow)


class StockPhotoReport(db.Model):
    """Someone shown a stock photo said it is the wrong car. One a person,
    for an administrator to weigh on the Admin page: a report takes nothing
    down by itself."""
    __table_args__ = (db.UniqueConstraint('stock_photo_id', 'who', name='uq_stock_photo_report_once'),)

    id = db.Column(db.Integer, primary_key=True)
    stock_photo_id = db.Column(db.Integer, db.ForeignKey('stock_photo.id', ondelete='CASCADE'), nullable=False, index=True)
    # 'u12' for an account; for a visitor a made-up name that says nothing of them (photos.visitor).
    who = db.Column(db.String(40), nullable=False)
    date_added = db.Column(db.DateTime, nullable=False, default=datetime.utcnow)


class VehicleLookup(db.Model):
    """One call to the paid registration lookup provider. Counts towards the
    account's monthly allowance, and answers later lookups of the same
    registration without another call (see garagesystem/cars/lookup.py)."""
    __table_args__ = (db.Index('ix_vehicle_lookup_user_id_date_added', 'user_id', 'date_added'),)

    id = db.Column(db.Integer, primary_key=True)
    user_id = db.Column(db.Integer, db.ForeignKey('user.id', ondelete='SET NULL'), nullable=True)
    garage_id = db.Column(db.Integer, db.ForeignKey('garage.id', ondelete='SET NULL'), nullable=True)
    # Set when the lookup was made from the home page by someone with no
    # account: their address, scrambled (see lookup.visitor_key). Cleared
    # after a few days by purge_stale_data.
    visitor_key = db.Column(db.String(32), nullable=True, index=True)
    registration = db.Column(db.String(20), nullable=False, index=True)   # no dashes or spaces
    provider = db.Column(db.String(30), nullable=False)
    success = db.Column(db.Boolean, nullable=False, default=False)
    # The provider answered, so the call is taken off the allowance.
    charged = db.Column(db.Boolean, nullable=False, default=True)
    data_json = db.Column(db.Text, nullable=True)       # the normalised details, on success
    raw_response = db.Column(db.Text, nullable=True)
    date_added = db.Column(db.DateTime, nullable=False, default=datetime.utcnow)

    def __repr__(self):
        return f'VehicleLookup({self.registration}, success={self.success})'


TASK_STATUSES = ('todo', 'parts', 'doing', 'done')


class Task(db.Model):
    """A card on the garage whiteboard."""
    id = db.Column(db.Integer, primary_key=True)
    # Always set, including for a car's cards, so garage-wide jobs are owned too.
    garage_id = db.Column(db.Integer, db.ForeignKey('garage.id'), nullable=False, index=True)
    # Blank for garage-wide jobs ("buy axle stands").
    car_id = db.Column(db.Integer, db.ForeignKey('car.id'), nullable=True)
    title = db.Column(db.String(200), nullable=False)
    notes = db.Column(db.Text, nullable=True)
    # todo | parts | doing | done | dismissed (an auto card that was binned)
    status = db.Column(db.String(20), nullable=False, default='todo', server_default='todo')
    priority = db.Column(db.String(10), nullable=False, default='normal', server_default='normal')
    colour = db.Column(db.String(20), nullable=False, default='yellow', server_default='yellow')
    due_date = db.Column(db.Date, nullable=True)
    due_mileage = db.Column(db.Integer, nullable=True)
    position = db.Column(db.Integer, nullable=False, default=0, server_default='0')
    # Cards raised automatically: 'schedule', 'service', 'nct', 'tax',
    # 'insurance' or 'stock'. source_key identifies the thing that's due and
    # its cycle, so a card is raised once per cycle (see board.utils).
    source = db.Column(db.String(20), nullable=False, default='manual', server_default='manual')
    source_key = db.Column(db.String(120), nullable=True, index=True)
    schedule_id = db.Column(
        db.Integer, db.ForeignKey('maintenance_schedule.id', ondelete='SET NULL'), nullable=True)
    stock_item_id = db.Column(
        db.Integer, db.ForeignKey('stock_item.id', ondelete='SET NULL'), nullable=True)
    # The service event logged when this card was completed.
    event_id = db.Column(
        db.Integer, db.ForeignKey('service_event.id', ondelete='SET NULL'), nullable=True)
    completed_at = db.Column(db.DateTime, nullable=True)
    date_added = db.Column(db.DateTime, nullable=False, default=datetime.utcnow)

    parts = db.relationship(
        'TaskPart', backref='task', lazy=True,
        cascade='all, delete-orphan', order_by='TaskPart.id'
    )
    schedule_item = db.relationship('MaintenanceSchedule', lazy=True)
    stock_item = db.relationship('StockItem', lazy=True)
    event = db.relationship('ServiceEvent', lazy=True)

    @property
    def is_open(self):
        return self.status in ('todo', 'parts', 'doing')

    @property
    def is_auto(self):
        return self.source != 'manual'

    def __repr__(self):
        return f'Task({self.title} [{self.status}])'


PART_STATUSES = ('needed', 'ordered', 'arrived')


class TaskPart(db.Model):
    """A part a whiteboard job needs. Becomes a line item when the job is
    logged as a service event."""
    id = db.Column(db.Integer, primary_key=True)
    task_id = db.Column(db.Integer, db.ForeignKey('task.id'), nullable=False)
    description = db.Column(db.String(300), nullable=False)
    part_number = db.Column(db.String(100), nullable=True)
    quantity = db.Column(db.Float, nullable=False, default=1.0)
    unit_cost = db.Column(db.Float, nullable=True)
    # Delivery charge for this part (or the whole order it came in).
    shipping_cost = db.Column(db.Float, nullable=True)
    status = db.Column(db.String(20), nullable=False, default='needed', server_default='needed')
    # Take it from the shelf instead of buying it.
    stock_item_id = db.Column(
        db.Integer, db.ForeignKey('stock_item.id', ondelete='SET NULL'), nullable=True)
    date_added = db.Column(db.DateTime, nullable=False, default=datetime.utcnow)

    stock_item = db.relationship('StockItem', lazy=True)

    @property
    def estimated_total(self):
        return round((self.unit_cost or 0) * self.quantity + (self.shipping_cost or 0), 2)

    def __repr__(self):
        return f'TaskPart({self.description})'


class ReminderSent(db.Model):
    """A reminder that went out, so the same thing isn't sent twice: an
    email (garagesystem.reminders), or with "p-" in front of the stage a
    notification on the person's phone (garagesystem.push)."""
    __table_args__ = (db.UniqueConstraint('user_id', 'source_key', 'stage'),)

    id = db.Column(db.Integer, primary_key=True)
    user_id = db.Column(db.Integer, db.ForeignKey('user.id'), nullable=False, index=True)
    # Same form as Task.source_key: "<subject>|<cycle>", e.g. "tax:3|2027-01-31".
    source_key = db.Column(db.String(120), nullable=False)
    stage = db.Column(db.String(10), nullable=False)   # soon | overdue | p-soon | p-overdue
    sent_at = db.Column(db.DateTime, nullable=False, default=datetime.utcnow)

    def __repr__(self):
        return f'ReminderSent(user={self.user_id}, {self.source_key}, {self.stage})'


# ── Purchases outlive what they point at ────────────────────
# SQLite reuses ids, so a purchase left pointing at a deleted car could come
# to point at a stranger's. Cut the tie as the row goes.

def _cut_purchases(model, column, also=()):
    from sqlalchemy import event

    @event.listens_for(model, 'before_delete')
    def _cut(mapper, connection, row):
        table = Purchase.__table__
        connection.execute(table.update().where(table.c[column] == row.id)
                           .values({name: None for name in (column,) + also}))


_cut_purchases(Car, 'car_id', also=('report_id',))
_cut_purchases(CarReport, 'report_id')
_cut_purchases(Garage, 'garage_id')
_cut_purchases(User, 'user_id')


class Device(db.Model):
    """A phone signed in through the app (garagesystem/api). Signing in makes
    one with a key of its own, so one phone can be signed out without the
    others; only the key's hash is kept. Deleting the row signs it out."""
    id = db.Column(db.Integer, primary_key=True)
    user_id = db.Column(db.Integer, db.ForeignKey('user.id', ondelete='CASCADE'), nullable=False, index=True)
    key_hash = db.Column(db.String(64), nullable=False, unique=True)
    name = db.Column(db.String(100), nullable=False, default='', server_default='')     # "iPhone"
    model = db.Column(db.String(50), nullable=True)                                     # "iPhone17,1"
    app_version = db.Column(db.String(20), nullable=True)
    # Where Apple delivers this phone's notifications, once it has allowed them.
    push_token = db.Column(db.String(200), nullable=True, index=True)
    # A build run from Xcode gets its notifications from Apple's test service.
    push_sandbox = db.Column(db.Boolean, nullable=False, default=False, server_default=db.false())
    # The one link to the site this phone's app has out just now (inapp.web_link).
    web_nonce = db.Column(db.String(32), nullable=True)
    date_added = db.Column(db.DateTime, nullable=False, default=datetime.utcnow)
    last_seen = db.Column(db.DateTime, nullable=False, default=datetime.utcnow)

    def __repr__(self):
        return f'Device({self.id}, user={self.user_id})'


class AppleToken(db.Model):
    """An external purchase token Apple gave the app for one of its users.
    Every sale made in the app is reported to Apple against the buyer's
    token, and so is a token that never bought anything. Kept when the
    account goes, since the report still has to be made."""
    id = db.Column(db.Integer, primary_key=True)
    user_id = db.Column(db.Integer, db.ForeignKey('user.id', ondelete='SET NULL'), nullable=True, index=True)
    external_purchase_id = db.Column(db.String(80), nullable=False, unique=True)
    token_type = db.Column(db.String(20), nullable=True)
    sandbox = db.Column(db.Boolean, nullable=False, default=False, server_default=db.false())
    created_at = db.Column(db.DateTime, nullable=True)      # Apple's dates, from the token itself
    expires_at = db.Column(db.DateTime, nullable=True)
    date_added = db.Column(db.DateTime, nullable=False, default=datetime.utcnow)
    # The last report made of it to Apple (garagesystem/apple.py).
    reported_at = db.Column(db.DateTime, nullable=True)
    request_identifier = db.Column(db.String(36), nullable=True)
    error = db.Column(db.String(500), nullable=True)

    def __repr__(self):
        return f'AppleToken({self.id}, {self.token_type})'


class AppleLine(db.Model):
    """One thing Apple is told about a sale made in the app: the sale, its
    refund, or a payment for a membership (garagesystem/apple.py). The id
    Apple knows it by is ours to make up and never changes."""
    id = db.Column(db.Integer, primary_key=True)
    line_item_id = db.Column(db.String(36), nullable=False, unique=True)
    apple_token_id = db.Column(db.Integer, db.ForeignKey('apple_token.id'), nullable=False, index=True)
    kind = db.Column(db.String(10), nullable=False)                 # 'buy', 'refund' or 'sub'
    purchase_id = db.Column(db.Integer, nullable=True, index=True)
    membership_payment_id = db.Column(db.Integer, nullable=True, index=True)
    amount_cents = db.Column(db.Integer, nullable=False)
    happened_at = db.Column(db.DateTime, nullable=False)
    reported_at = db.Column(db.DateTime, nullable=True)             # when Apple accepted it
    request_identifier = db.Column(db.String(36), nullable=True)    # the report it went in
    error = db.Column(db.String(500), nullable=True)                # what Apple said, if it refused
    date_added = db.Column(db.DateTime, nullable=False, default=datetime.utcnow)

    def __repr__(self):
        return f'AppleLine({self.kind}, {self.line_item_id})'


@db.event.listens_for(Garage.tier, 'set', active_history=True)
def _plan_changed(garage, tier, was, _):
    """However the plan changes, the cars that stay open can be chosen again."""
    if isinstance(was, str) and tier != was:
        from garagesystem import tiers
        with db.session.no_autoflush:
            tiers.choose_again(garage)
