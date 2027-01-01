"""
Access tokens for the BPADemo machine test users (stages 06, 07, 10 and 11).

Each call gives the test user a new random password, signs in with it once (admin flow, which needs the
caller's IAM credentials) and returns only the access token. The password is never printed, logged or stored,
and it changes on every run. These users exist only for automated tests; people sign in to the demo UI with
their own accounts and passwords.
"""
import secrets
import string

import boto3


def _password():
    pick = lambda chars, n: [secrets.choice(chars) for _ in range(n)]
    chars = pick(string.ascii_uppercase, 6) + pick(string.ascii_lowercase, 6) + pick(string.digits, 6) + pick("!#%+-=?_", 4)
    secrets.SystemRandom().shuffle(chars)
    return "".join(chars)


def access_token(pool_id, client_id, username, region="eu-north-1"):
    idp = boto3.client("cognito-idp", region_name=region)
    password = _password()
    idp.admin_set_user_password(UserPoolId=pool_id, Username=username, Password=password, Permanent=True)
    r = idp.admin_initiate_auth(UserPoolId=pool_id, ClientId=client_id, AuthFlow="ADMIN_USER_PASSWORD_AUTH",
                                AuthParameters={"USERNAME": username, "PASSWORD": password})
    del password
    return r["AuthenticationResult"]["AccessToken"]
