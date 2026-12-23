from flask_wtf import FlaskForm
from wtforms import StringField, PasswordField, BooleanField, SubmitField
from wtforms.validators import DataRequired, Length, Email, EqualTo, ValidationError

# bcrypt only looks at the first 72 bytes of a password, so don't accept more
# and let someone think the rest counts.
PASSWORD_RULES = [DataRequired(), Length(min=8, max=72)]


def _strip(value):
    return value.strip() if isinstance(value, str) else value


def _no_markup(form, field):
    # A name goes into emails and pages; keep out anything that looks like a link or tag.
    if any(ch in (field.data or '') for ch in '<>/\\@'):
        raise ValidationError('Please use letters only.')


NAME_RULES = [DataRequired(), Length(max=60), _no_markup]


class LoginForm(FlaskForm):
    email = StringField('Email', validators=[DataRequired(), Length(max=120)])
    password = PasswordField('Password', validators=[DataRequired()])
    remember = BooleanField('Remember Me')
    submit = SubmitField('Login')


class RegisterForm(FlaskForm):
    first_name = StringField('First name', validators=NAME_RULES, filters=[_strip])
    last_name = StringField('Last name', validators=NAME_RULES, filters=[_strip])
    email = StringField('Email', validators=[DataRequired(), Email(), Length(max=120)])
    password = PasswordField('Password', validators=PASSWORD_RULES)
    confirm_password = PasswordField(
        'Confirm Password',
        validators=[DataRequired(), EqualTo('password', message='Passwords must match.')]
    )
    # Required for public sign-up; checked in the route (first-time setup skips it).
    accept_terms = BooleanField('I agree to the terms of use and privacy policy')
    submit = SubmitField('Create Account')

    # An email that's already registered is deliberately NOT an error here:
    # the page behaves the same either way (see users.routes.register), so it
    # can't be used to find out who has an account.


class NameForm(FlaskForm):
    first_name = StringField('First name', validators=NAME_RULES, filters=[_strip])
    last_name = StringField('Last name', validators=NAME_RULES, filters=[_strip])
    submit = SubmitField('Save')


class ChangePasswordForm(FlaskForm):
    current_password = PasswordField('Current password', validators=[DataRequired()])
    password = PasswordField('New password', validators=PASSWORD_RULES)
    confirm_password = PasswordField(
        'Confirm new password',
        validators=[DataRequired(), EqualTo('password', message='Passwords must match.')]
    )
    submit = SubmitField('Change password')


class DeleteAccountForm(FlaskForm):
    password = PasswordField('Your password', validators=[DataRequired()])
    confirm = StringField('Type DELETE to confirm', validators=[DataRequired()])
    submit = SubmitField('Delete my account')

    def validate_confirm(self, field):
        if field.data.strip() != 'DELETE':
            raise ValidationError('Type DELETE in capitals to confirm.')


class RequestResetForm(FlaskForm):
    email = StringField('Email', validators=[DataRequired(), Email()])
    submit = SubmitField('Request Password Reset')


class ResetPasswordForm(FlaskForm):
    password = PasswordField('New Password', validators=PASSWORD_RULES)
    confirm_password = PasswordField(
        'Confirm New Password',
        validators=[DataRequired(), EqualTo('password', message='Passwords must match.')]
    )
    submit = SubmitField('Reset Password')
