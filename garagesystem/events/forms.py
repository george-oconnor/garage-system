from flask_wtf import FlaskForm
from flask_wtf.file import FileField, FileAllowed
from wtforms import (
    StringField, IntegerField, FloatField, SelectField,
    TextAreaField, DateField, SubmitField, BooleanField, SelectMultipleField
)
from wtforms.validators import DataRequired, InputRequired, Optional, Length, NumberRange, ValidationError
from datetime import date as dt_date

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

TAX_CLASSES = [
    ('', '— Select —'),
    ('Personal', 'Personal'),
    ('Commercial', 'Commercial'),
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
    mileage_at_event_unit = SelectField('Unit', choices=MILEAGE_UNITS, default='km', validators=[Optional()])
    garage_name = StringField('Garage / Provider', validators=[Optional(), Length(max=200)])
    garage_address = StringField('Address', validators=[Optional(), Length(max=300)])
    invoice_number = StringField('Invoice / Reference No.', validators=[Optional(), Length(max=100)])
    notes = TextAreaField('Notes', validators=[Optional()])
    # Third-party only: upload invoice PDF and its total cost (instead of manual line items)
    invoice_pdf = FileField('Invoice PDF',
                            validators=[Optional(), FileAllowed(['pdf'], 'PDF files only.')])
    total_cost_override = FloatField('Total Cost (€)',
                                     validators=[Optional(), NumberRange(min=0)])
    # NCT-specific
    nct_result = SelectField('NCT Result', choices=NCT_RESULTS, validators=[Optional()])
    nct_cert = FileField('NCT Certificate (PDF)',
                         validators=[Optional(), FileAllowed(['pdf'], 'PDF files only.')])
    nct_next_due = DateField('Next NCT Due (optional override)', validators=[Optional()])
    # Tax / Insurance
    expiry_date = DateField('Valid until', validators=[Optional()])
    # Tax only: decides whether the car takes the NCT or the CVRT
    tax_class = SelectField('Tax class', choices=TAX_CLASSES, validate_choice=False)  # checked in validate_tax_class
    # Maintenance schedule items this event covered (choices set per car)
    schedule_items = SelectMultipleField('Maintenance schedule items done', coerce=int, validators=[Optional()])
    submit = SubmitField('Save Event')

    def validate_tax_class(self, field):
        if self.event_type.data == 'Tax' and field.data not in ('Personal', 'Commercial'):
            raise ValidationError('Choose whether the car is taxed as personal or commercial.')


class EditEventForm(FlaskForm):
    title = StringField('Title', validators=[DataRequired(), Length(max=200)])
    event_type = SelectField('Event Type', choices=EVENT_TYPES, validators=[DataRequired()])
    provider_type = SelectField('Who did the work?', choices=PROVIDER_TYPES,
                                validators=[DataRequired()])
    date = DateField('Date', validators=[DataRequired()])
    mileage_at_event = IntegerField('Mileage at Event', validators=[Optional()])
    mileage_at_event_unit = SelectField('Unit', choices=MILEAGE_UNITS, default='km', validators=[Optional()])
    garage_name = StringField('Garage / Provider', validators=[Optional(), Length(max=200)])
    garage_address = StringField('Address', validators=[Optional(), Length(max=300)])
    invoice_number = StringField('Invoice / Reference No.', validators=[Optional(), Length(max=100)])
    notes = TextAreaField('Notes', validators=[Optional()])
    # Third-party only
    invoice_pdf = FileField('Replace Invoice PDF',
                            validators=[Optional(), FileAllowed(['pdf'], 'PDF files only.')])
    remove_invoice = BooleanField('Remove existing invoice PDF')
    total_cost_override = FloatField('Total Cost (€)',
                                     validators=[Optional(), NumberRange(min=0)])
    # NCT-specific
    nct_result = SelectField('NCT Result', choices=NCT_RESULTS, validators=[Optional()])
    nct_cert = FileField('Replace NCT Certificate (PDF)',
                         validators=[Optional(), FileAllowed(['pdf'], 'PDF files only.')])
    remove_nct_cert = BooleanField('Remove existing certificate')
    nct_next_due = DateField('Next NCT Due (optional override)', validators=[Optional()])
    expiry_date = DateField('Valid until', validators=[Optional()])
    # Tax only: decides whether the car takes the NCT or the CVRT
    tax_class = SelectField('Tax class', choices=TAX_CLASSES, validate_choice=False)  # checked in validate_tax_class
    schedule_items = SelectMultipleField('Maintenance schedule items done', coerce=int, validators=[Optional()])
    submit = SubmitField('Update Event')

    def validate_tax_class(self, field):
        if self.event_type.data == 'Tax' and field.data not in ('Personal', 'Commercial'):
            raise ValidationError('Choose whether the car is taxed as personal or commercial.')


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
