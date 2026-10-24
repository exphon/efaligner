from flask_wtf import FlaskForm
from wtforms import StringField, PasswordField, SubmitField, IntegerField, BooleanField
from wtforms.validators import DataRequired, Email, EqualTo, Length, ValidationError
try:
    from .models import User
except ImportError:
    from models import User


class SignupForm(FlaskForm):
    username = StringField('Username', validators=[
        DataRequired(message='Please enter a username.'),
        Length(min=3, max=80, message='Username must be between 3-80 characters.')
    ])
    email = StringField('Email', validators=[
        DataRequired(message='Please enter an email address.'),
        Email(message='Please enter a valid email address.')
    ])
    password = PasswordField('Password', validators=[
        DataRequired(message='Please enter a password.'),
        Length(min=6, message='Password must be at least 6 characters.')
    ])
    password2 = PasswordField('Confirm Password', validators=[
        DataRequired(message='Please confirm your password.'),
        EqualTo('password', message='Passwords do not match.')
    ])
    submit = SubmitField('Sign Up')
    
    def validate_username(self, username):
        user = User.query.filter_by(username=username.data).first()
        if user:
            raise ValidationError('Username already taken.')
    
    def validate_email(self, email):
        user = User.query.filter_by(email=email.data).first()
        if user:
            raise ValidationError('Email already registered.')


class LoginForm(FlaskForm):
    username = StringField('Username', validators=[
        DataRequired(message='Please enter your username.')
    ])
    password = PasswordField('Password', validators=[
        DataRequired(message='Please enter your password.')
    ])
    remember = BooleanField('Remember Me')
    captcha = IntegerField('Security Code', validators=[
        DataRequired(message='Please enter the security code.')
    ])
    submit = SubmitField('Login')


class ForgotPasswordForm(FlaskForm):
    email = StringField('Email', validators=[
        DataRequired(message='Please enter your email address.'),
        Email(message='Please enter a valid email address.')
    ])
    submit = SubmitField('Reset Password')
