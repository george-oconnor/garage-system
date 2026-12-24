"""Uploaded files: invoices, NCT certificates and car photos.

They live outside the static folder, under UPLOAD_DIR/<garage id>/<kind>/, so
nginx never serves them. The only way to read one is through a route that has
already checked the car or event belongs to the logged-in user's garage (see
garagesystem.tenancy), which then calls send_upload().

Uploads are checked by content, not by the name the browser sent: a PDF must
start with a PDF header and a photo must be a JPEG, PNG or WebP. The stored
name is generated here and never contains anything the user typed.
"""
import os
import re
import shutil
import uuid

from flask import abort, current_app, send_file
from wtforms.validators import ValidationError

CAR_IMAGES = 'car_images'
INVOICES = 'invoices'
NCT_CERTS = 'nct_certs'
KINDS = (CAR_IMAGES, INVOICES, NCT_CERTS)

MIMETYPES = {'.pdf': 'application/pdf', '.jpg': 'image/jpeg', '.png': 'image/png', '.webp': 'image/webp'}

_SAFE_NAME = re.compile(r'^[A-Za-z0-9_]+\.(pdf|jpg|jpeg|png|webp)$')


def upload_root():
    return os.path.abspath(current_app.config['UPLOAD_DIR'])


def upload_path(garage_id, kind, filename):
    """Where a stored file lives. None for a name this module wouldn't have
    generated, so a doctored filename can't reach outside the garage's folder."""
    if kind not in KINDS or not filename or not _SAFE_NAME.match(filename):
        return None
    return os.path.join(upload_root(), str(int(garage_id)), kind, filename)


def existing_path(garage_id, kind, filename):
    path = upload_path(garage_id, kind, filename)
    return path if path and os.path.isfile(path) else None


# ── Checking what was uploaded ──────────────────────────────

def _head(upload, size=16):
    stream = upload.stream
    stream.seek(0)
    head = stream.read(size)
    stream.seek(0)
    return head


def is_pdf(upload):
    return _head(upload).startswith(b'%PDF-')


def image_extension(upload):
    """'.jpg', '.png' or '.webp' from the file's own header, else None."""
    head = _head(upload)
    if head.startswith(b'\xff\xd8\xff'):
        return '.jpg'
    if head.startswith(b'\x89PNG\r\n\x1a\n'):
        return '.png'
    if head[:4] == b'RIFF' and head[8:12] == b'WEBP':
        return '.webp'
    return None


def _has_file(field):
    return bool(field.data and getattr(field.data, 'filename', ''))


class PdfContent:
    """WTForms validator: the upload really is a PDF, whatever it's called."""

    def __call__(self, form, field):
        if _has_file(field) and not is_pdf(field.data):
            raise ValidationError("That file isn't a PDF.")


def document_extension(upload):
    """'.pdf', '.jpg', '.png' or '.webp' from the file's own header, else None."""
    return '.pdf' if is_pdf(upload) else image_extension(upload)


class DocumentContent:
    """WTForms validator: the upload really is a PDF or a JPEG, PNG or WebP photo."""

    def __call__(self, form, field):
        if _has_file(field) and document_extension(field.data) is None:
            raise ValidationError('The file must be a PDF or a JPEG, PNG or WebP photo.')


class ImageContent:
    """WTForms validator: the upload really is a JPEG, PNG or WebP image."""

    def __call__(self, form, field):
        if _has_file(field) and image_extension(field.data) is None:
            raise ValidationError('The photo must be a JPEG, PNG or WebP image.')


# ── Saving, deleting, serving ───────────────────────────────

def save_upload(upload, garage_id, kind, prefix, extension):
    """Store an upload (already validated by the form) and return its filename."""
    filename = f'{prefix}_{uuid.uuid4().hex[:12]}{extension}'
    path = upload_path(garage_id, kind, filename)
    os.makedirs(os.path.dirname(path), exist_ok=True)
    upload.save(path)
    return filename


def delete_upload(garage_id, kind, filename):
    path = existing_path(garage_id, kind, filename)
    if path:
        try:
            os.remove(path)
        except OSError as exc:
            current_app.logger.warning(f'Could not remove upload {path}: {exc}')


def delete_garage_uploads(garage_id):
    shutil.rmtree(os.path.join(upload_root(), str(int(garage_id))), ignore_errors=True)


def send_upload(garage_id, kind, filename, **kwargs):
    """Send a stored file. The caller must already have checked that the row
    naming it belongs to the current garage."""
    path = existing_path(garage_id, kind, filename)
    if path is None:
        abort(404)
    response = send_file(path, mimetype=MIMETYPES.get(os.path.splitext(path)[1].lower()), max_age=0, **kwargs)
    # Private to the garage: no shared caches, and never guess at the type.
    response.headers['Cache-Control'] = 'private, max-age=3600' if kind == CAR_IMAGES else 'private, no-store'
    response.headers['X-Content-Type-Options'] = 'nosniff'
    return response


# ── One-off: files saved before uploads were private ────────

def move_legacy_uploads():
    """Move files from the old public static folders into their garage's
    private folder. Safe to run again: files already moved are skipped.
    Returns (moved, missing, orphans)."""
    from garagesystem.models import Car, ServiceEvent

    static = current_app.static_folder
    wanted = []   # (kind, filename, garage_id)
    for car in Car.query.filter(Car.image_custom.isnot(None)):
        wanted.append((CAR_IMAGES, car.image_custom, car.garage_id))
    for event in ServiceEvent.query.filter(
            ServiceEvent.invoice_filename.isnot(None) | ServiceEvent.nct_cert_filename.isnot(None)):
        if event.invoice_filename:
            wanted.append((INVOICES, event.invoice_filename, event.car.garage_id))
        if event.nct_cert_filename:
            wanted.append((NCT_CERTS, event.nct_cert_filename, event.car.garage_id))

    moved, missing = 0, []
    for kind, filename, garage_id in wanted:
        dest = upload_path(garage_id, kind, filename)
        if dest is None:
            missing.append(f'{kind}/{filename} (unexpected name)')
            continue
        if os.path.isfile(dest):
            continue
        src = os.path.join(static, kind, os.path.basename(filename))
        if not os.path.isfile(src):
            missing.append(f'{kind}/{filename}')
            continue
        os.makedirs(os.path.dirname(dest), exist_ok=True)
        shutil.move(src, dest)
        moved += 1

    # Anything still in the old folders belongs to no row; it stays public
    # until someone removes it, so say so.
    orphans = []
    for kind in KINDS:
        folder = os.path.join(static, kind)
        if os.path.isdir(folder):
            orphans.extend(f'{kind}/{name}' for name in sorted(os.listdir(folder)) if not name.startswith('.'))
    return moved, missing, orphans
