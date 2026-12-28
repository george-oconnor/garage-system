from flask_wtf import FlaskForm
from flask_wtf.file import FileField, FileAllowed
from garagesystem.uploads import DocumentContent, PdfContent
from wtforms import (
    StringField, IntegerField, FloatField, SelectField,
    TextAreaField, DateField, SubmitField, BooleanField, SelectMultipleField
)
from wtforms.validators import DataRequired, InputRequired, Optional, Length, NumberRange
from datetime import date as dt_date
from garagesystem.units import distance_unit

EVENT_TYPES = [
    ('Service', 'Service'),
    ('Repair', 'Repair'),
    ('Maintenance', 'Maintenance'),
    ('NCT', 'NCT'),
    ('Tax', 'Tax'),
    ('Insurance', 'Insurance'),
    ('Inspection', 'Inspection'),
    ('Modification', 'Modification'),
    ('Purchase', 'Purchase'),
    ('Other', 'Other'),
]

ITEM_TYPES = [
    ('Parts', 'Parts'),
    ('Labour', 'Labour'),
    ('Consumables', 'Consumables'),
    ('Other', 'Other'),
]

NCT_RESULTS = [
    ('', '— Select result —'),
    ('Pass', 'Pass'),
    ('Fail', 'Fail'),
]

PROVIDER_TYPES = [
    ('Self', 'Self — I did this work'),
    ('ThirdParty', 'Third-party garage / provider'),
]

MILEAGE_UNITS = [
    ('km', 'km'),
    ('mi', 'mi'),
]


class AddEventForm(FlaskForm):
    title = StringField('Title', validators=[DataRequired(), Length(max=200)])
    event_type = SelectField('Event Type', choices=EVENT_TYPES, validators=[DataRequired()])
    provider_type = SelectField('Who did the work?', choices=PROVIDER_TYPES,
                                validators=[DataRequired()], default='Self')
    date = DateField('Date', validators=[DataRequired()], default=dt_date.today)
    mileage_at_event = IntegerField('Mileage at Event', validators=[Optional()])
    mileage_at_event_unit = SelectField('Unit', choices=MILEAGE_UNITS, default=distance_unit, validators=[Optional()])
    garage_name = StringField('Garage / Provider', validators=[Optional(), Length(max=200)])
    garage_address = StringField('Address', validators=[Optional(), Length(max=300)])
    invoice_number = StringField('Invoice / Reference No.', validators=[Optional(), Length(max=100)])
    notes = TextAreaField('Notes', validators=[Optional()])
    # Third-party only: upload invoice PDF and its total cost (instead of manual line items)
    invoice_pdf = FileField('Invoice PDF',
                            validators=[Optional(), FileAllowed(['pdf'], 'PDF files only.'), PdfContent()])
    total_cost_override = FloatField('Total Cost (€)',
                                     validators=[Optional(), NumberRange(min=0)])
    # NCT-specific
    nct_result = SelectField('NCT Result', choices=NCT_RESULTS, validators=[Optional()])
    nct_cert = FileField('Test report or pass statement (PDF)',
                         validators=[Optional(), FileAllowed(['pdf'], 'PDF files only.'), PdfContent()])
    certificate = FileField('Certificate, when it arrives (PDF or photo)',
                            validators=[Optional(), FileAllowed(['pdf', 'jpg', 'jpeg', 'png', 'webp'],
                                                                'A PDF or a photo only.'), DocumentContent()])
    nct_next_due = DateField('Next NCT Due (optional override)', validators=[Optional()])
    # Tax / Insurance
    expiry_date = DateField('Valid until', validators=[Optional()])
    # Maintenance schedule items this event covered (choices set per car)
    schedule_items = SelectMultipleField('Maintenance schedule items done', coerce=int, validators=[Optional()])
    submit = SubmitField('Save Event')


class EditEventForm(FlaskForm):
    title = StringField('Title', validators=[DataRequired(), Length(max=200)])
    event_type = SelectField('Event Type', choices=EVENT_TYPES, validators=[DataRequired()])
    provider_type = SelectField('Who did the work?', choices=PROVIDER_TYPES,
                                validators=[DataRequired()])
    date = DateField('Date', validators=[DataRequired()])
    mileage_at_event = IntegerField('Mileage at Event', validators=[Optional()])
    mileage_at_event_unit = SelectField('Unit', choices=MILEAGE_UNITS, default=distance_unit, validators=[Optional()])
    garage_name = StringField('Garage / Provider', validators=[Optional(), Length(max=200)])
    garage_address = StringField('Address', validators=[Optional(), Length(max=300)])
    invoice_number = StringField('Invoice / Reference No.', validators=[Optional(), Length(max=100)])
    notes = TextAreaField('Notes', validators=[Optional()])
    # Third-party only
    invoice_pdf = FileField('Replace Invoice PDF',
                            validators=[Optional(), FileAllowed(['pdf'], 'PDF files only.'), PdfContent()])
    remove_invoice = BooleanField('Remove existing invoice PDF')
    total_cost_override = FloatField('Total Cost (€)',
                                     validators=[Optional(), NumberRange(min=0)])
    # NCT-specific
    nct_result = SelectField('NCT Result', choices=NCT_RESULTS, validators=[Optional()])
    nct_cert = FileField('Test report or pass statement (PDF)',
                         validators=[Optional(), FileAllowed(['pdf'], 'PDF files only.'), PdfContent()])
    certificate = FileField('Certificate, when it arrives (PDF or photo)',
                            validators=[Optional(), FileAllowed(['pdf', 'jpg', 'jpeg', 'png', 'webp'],
                                                                'A PDF or a photo only.'), DocumentContent()])
    remove_nct_cert = BooleanField('Remove existing certificate')
    nct_next_due = DateField('Next NCT Due (optional override)', validators=[Optional()])
    expiry_date = DateField('Valid until', validators=[Optional()])
    schedule_items = SelectMultipleField('Maintenance schedule items done', coerce=int, validators=[Optional()])
    submit = SubmitField('Update Event')


class AddLineItemForm(FlaskForm):
    # Optional: take it from the shelf (choices set in the route). Fills in the
    # description, part number and cost, and deducts the quantity from stock.
    stock_item_id = SelectField('From the shelf', coerce=int, default=0, validators=[Optional()])
    description = StringField('Description', validators=[Optional(), Length(max=300)])
    item_type = SelectField('Type', choices=ITEM_TYPES, validators=[DataRequired()])
    part_number = StringField('Part No.', validators=[Optional(), Length(max=100)])
    quantity = FloatField('Qty', validators=[DataRequired(), NumberRange(min=0.001)])
    # InputRequired, not DataRequired: a €0 item (e.g. leftovers from the shelf) is valid.
    unit_cost = FloatField('Unit Cost (€)', validators=[InputRequired(), NumberRange(min=0)])
    shipping_cost = FloatField('Shipping (€)', validators=[Optional(), NumberRange(min=0)])
    submit = SubmitField('Add Item')

    def validate(self, extra_validators=None):
        if not super().validate(extra_validators):
            return False
        if not (self.description.data or '').strip() and not self.stock_item_id.data:
            self.description.errors.append('Description is required.')
            return False
        return True


class CertificateForm(FlaskForm):
    """The certificate on its own, added from the event's page once it arrives."""
    certificate = FileField('Certificate', validators=[
        DataRequired(), FileAllowed(['pdf', 'jpg', 'jpeg', 'png', 'webp'], 'A PDF or a photo only.'), DocumentContent()])
