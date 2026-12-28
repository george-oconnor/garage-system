from flask_wtf import FlaskForm
from flask_wtf.file import FileField, FileAllowed
from garagesystem.uploads import ImageContent
from wtforms import (
    StringField, IntegerField, FloatField, SelectField,
    TextAreaField, DateField, SubmitField
)
from wtforms.validators import DataRequired, Optional, Length, NumberRange, ValidationError
from datetime import date as dt_date
from garagesystem.units import distance_unit


class PlateSearchForm(FlaskForm):
    registration = StringField('Registration Number', validators=[DataRequired(), Length(max=20)])
    submit = SubmitField('Look Up Plate')

FUEL_TYPES = [
    ('', 'Select fuel type...'),
    ('Petrol', 'Petrol'),
    ('Diesel', 'Diesel'),
    ('Electric', 'Electric'),
    ('Hybrid Petrol', 'Hybrid Petrol'),
    ('Hybrid Diesel', 'Hybrid Diesel'),
    ('Other', 'Other'),
]

TRANSMISSIONS = [
    ('', 'Select transmission...'),
    ('Manual', 'Manual'),
    ('Automatic', 'Automatic'),
    ('Semi-Automatic', 'Semi-Automatic'),
    ('Other', 'Other'),
]

MILEAGE_UNITS = [
    ('km', 'km'),
    ('mi', 'mi'),
]


class AddCarForm(FlaskForm):
    registration = StringField('Registration', validators=[DataRequired(), Length(max=20)])
    make = StringField('Make', validators=[DataRequired(), Length(max=100)])
    model = StringField('Model', validators=[DataRequired(), Length(max=100)])
    variant = StringField('Variant / Trim', validators=[Optional(), Length(max=200)])
    year = IntegerField('Year', validators=[Optional()])
    color = StringField('Colour', validators=[Optional(), Length(max=50)])
    vin = StringField('VIN', validators=[Optional(), Length(max=50)])
    engine_size = StringField('Engine Size (e.g. 1.6)', validators=[Optional(), Length(max=20)])
    fuel_type = SelectField('Fuel Type', choices=FUEL_TYPES, validators=[Optional()])
    transmission = SelectField('Transmission', choices=TRANSMISSIONS, validators=[Optional()])
    current_mileage = IntegerField('Current Mileage', validators=[Optional()])
    current_mileage_unit = SelectField('Unit', choices=MILEAGE_UNITS, default=distance_unit, validators=[Optional()])
    purchase_date = DateField('Purchase Date', validators=[Optional()])
    purchase_price = FloatField('Purchase Price (€)', validators=[Optional()])
    purchase_mileage = IntegerField('Mileage at Purchase', validators=[Optional()])
    purchase_mileage_unit = SelectField('Unit', choices=MILEAGE_UNITS, default=distance_unit, validators=[Optional()])
    notes = TextAreaField('Notes', validators=[Optional()])
    submit = SubmitField('Save Car')

    def validate_registration(self, field):
        from garagesystem.tenancy import all_cars_query
        normalized = field.data.upper().strip()
        car = all_cars_query().filter_by(registration=normalized).first()
        if car:
            raise ValidationError('You already have a car with this registration.')


class EditCarForm(FlaskForm):
    registration = StringField('Registration', validators=[DataRequired(), Length(max=20)])
    make = StringField('Make', validators=[DataRequired(), Length(max=100)])
    model = StringField('Model', validators=[DataRequired(), Length(max=100)])
    variant = StringField('Variant / Trim', validators=[Optional(), Length(max=200)])
    year = IntegerField('Year', validators=[Optional()])
    color = StringField('Colour', validators=[Optional(), Length(max=50)])
    vin = StringField('VIN', validators=[Optional(), Length(max=50)])
    engine_size = StringField('Engine Size (e.g. 1.6)', validators=[Optional(), Length(max=20)])
    fuel_type = SelectField('Fuel Type', choices=FUEL_TYPES, validators=[Optional()])
    transmission = SelectField('Transmission', choices=TRANSMISSIONS, validators=[Optional()])
    current_mileage = IntegerField('Current Mileage', validators=[Optional()])
    current_mileage_unit = SelectField('Unit', choices=MILEAGE_UNITS, default=distance_unit, validators=[Optional()])
    purchase_date = DateField('Purchase Date', validators=[Optional()])
    purchase_price = FloatField('Purchase Price (€)', validators=[Optional()])
    purchase_mileage = IntegerField('Mileage at Purchase', validators=[Optional()])
    purchase_mileage_unit = SelectField('Unit', choices=MILEAGE_UNITS, default=distance_unit, validators=[Optional()])
    notes = TextAreaField('Notes', validators=[Optional()])
    image = FileField('Photo', validators=[Optional(), FileAllowed(['jpg', 'jpeg', 'png', 'webp'], 'Images only'), ImageContent()])
    submit = SubmitField('Update Car')


class AddMileageForm(FlaskForm):
    mileage = IntegerField('Mileage', validators=[DataRequired()])
    mileage_unit = SelectField('Unit', choices=MILEAGE_UNITS, default=distance_unit, validators=[Optional()])
    date = DateField('Date', validators=[DataRequired()], default=dt_date.today)
    notes = StringField('Notes', validators=[Optional(), Length(max=300)])
    submit = SubmitField('Log Mileage')
