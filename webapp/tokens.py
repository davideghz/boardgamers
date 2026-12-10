from django.contrib.auth.tokens import PasswordResetTokenGenerator


class EmailVerificationTokenGenerator(PasswordResetTokenGenerator):
    """
    Tokens of the email verification links. Unlike the password reset ones they survive a login:
    who signs up often logs in before opening the email. They stay valid until they expire, so a
    mail scanner opening the link first doesn't use it up; changing email or password voids them.
    """
    key_salt = 'webapp.tokens.EmailVerificationTokenGenerator'

    def _make_hash_value(self, user, timestamp):
        return f'{user.pk}{user.password}{timestamp}{user.email}'


email_verification_token_generator = EmailVerificationTokenGenerator()
