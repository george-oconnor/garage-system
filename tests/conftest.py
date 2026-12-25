import os
import tempfile

# Must be set before the app (and its Config) is imported.
os.environ['DATABASE_URL'] = 'sqlite://'

import pytest
from flask.testing import FlaskClient
from jinja2 import FileSystemBytecodeCache

from garagesystem import bcrypt, create_app, db as _db, limiter, mail
from garagesystem.models import User
from garagesystem.tenancy import create_user_with_garage


class FreshContextClient(FlaskClient):
    """Runs each request in its own app context, as in production. The tests
    themselves sit inside one long-lived app context, and without this every
    request would share its flask.g: the logged-in user and garage cached by
    one request would leak into the next, even from a different client."""

    def open(self, *args, **kwargs):
        with self.application.app_context():
            response = super().open(*args, **kwargs)
        # The request used its own database session; make the test's session
        # re-read anything it had already loaded.
        _db.session.expire_all()
        return response


# Every test builds its own app, and each app would compile every template it
# shows from scratch. Compiled once and kept here for the whole run instead.
_TEMPLATES = FileSystemBytecodeCache(tempfile.mkdtemp())


@pytest.fixture
def app():
    app = create_app()
    app.jinja_env.bytecode_cache = _TEMPLATES
    app.test_client_class = FreshContextClient
    app.config.update(
        TESTING=True,
        WTF_CSRF_ENABLED=False,
        SESSION_COOKIE_SECURE=False,   # the test client talks plain http
        SESSION_FILE_DIR=tempfile.mkdtemp(),
        UPLOAD_DIR=tempfile.mkdtemp(),     # never the real instance/uploads
        BCRYPT_LOG_ROUNDS=4,               # the weakest allowed: full strength was over half the run
    )
    bcrypt.init_app(app)               # re-read, so the setting above takes
    limiter.enabled = False            # switched on by the tests that are about limits
    mail.outbox.clear()
    with app.app_context():
        _db.create_all()
        # The garage every test works in (id 1, see factories.GARAGE_ID).
        create_user_with_garage('tester', 'tester@example.com', 'x', is_admin=True, verified=True)
        _db.session.commit()
        yield app
        _db.session.remove()
        _db.drop_all()


@pytest.fixture
def db(app):
    return _db


def login(client, user):
    """Log the test client in as this user without going through the form."""
    with client.session_transaction() as sess:
        sess['_user_id'] = str(user.id)
        sess['_fresh'] = True
    return client


@pytest.fixture
def user(app):
    return User.query.filter_by(email='tester@example.com').one()


@pytest.fixture
def client(app, user):
    return login(app.test_client(), user)
