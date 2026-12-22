from flask_wtf import FlaskForm
from wtforms import StringField, PasswordField, BooleanField, SubmitField
from wtforms.validators import DataRequired, Length, Email, EqualTo, Regexp, ValidationError

# bcrypt only looks at the first 72 bytes of a password, so don't accept more
# and let someone think the rest counts.
PASSWORD_RULES = [DataRequired(), Length(min=8, max=72)]


class LoginForm(FlaskForm):
    username = StringField('Username or email', validators=[DataRequired(), Length(max=120)])
    password = PasswordField('Password', validators=[DataRequired()])
    remember = BooleanField('Remember Me')
    submit = SubmitField('Login')


class RegisterForm(FlaskForm):
    username = StringField('Username', validators=[
        DataRequired(), Length(min=3, max=50),
        Regexp(r'^[A-Za-z0-9_.-]+$', message='Letters, numbers, dots, dashes and underscores only.'),
    ])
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
    def validate_username(self, field):
        from garagesystem.models import User
        from garagesystem import db
        taken = User.query.filter(db.func.lower(User.username) == field.data.strip().lower()).first()
        if taken:
            raise ValidationError('Username already taken.')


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
