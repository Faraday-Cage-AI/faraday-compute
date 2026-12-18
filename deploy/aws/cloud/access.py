"""AWS Cognito email sign-in. Only allow-listed user IDs can open this workspace."""

import base64
import hashlib
import hmac
import json
import os
import re
import time
from functools import cache

import botocore.session
from botocore.config import Config
from botocore.exceptions import ClientError

CHALLENGE = "__Host-fc-challenge"
SESSION = "__Host-fc-session"
REFRESH = "__Host-fc-renew"


@cache
def aws(service):
    return botocore.session.get_session().create_client(
        service,
        region_name=os.environ["AWS_REGION"],
        config=Config(
            connect_timeout=3,
            read_timeout=25 if service == "lambda" else 5,
            ignore_configured_endpoint_urls=True,
            retries={"total_max_attempts": 1},
        ),
    )


def cookie(name, value="", seconds=0):
    return f"{name}={value}; Max-Age={seconds}; Path=/; HttpOnly; Secure; SameSite=Lax"


def cookies(items):
    result = {}
    for header in items:
        for item in header.split(";"):
            key, _, value = item.strip().partition("=")
            if key in (SESSION, CHALLENGE, REFRESH):
                if key in result or len(value) > 4096:
                    return {}
                result[key] = value
    return result


def pack(raw):
    return base64.urlsafe_b64encode(raw).decode().rstrip("=")


def unpack(value):
    return base64.b64decode(value + "=" * (-len(value) % 4), altchars=b"-_", validate=True)


@cache
def secret():
    client = aws("cognito-idp").describe_user_pool_client(
        UserPoolId=os.environ["POOL"], ClientId=os.environ["CLIENT"]
    )["UserPoolClient"]
    return client["ClientSecret"].encode()


def signature(message):
    return hmac.new(secret(), message.encode(), hashlib.sha256).digest()


def auth_params(username):
    return dict(
        USERNAME=username,
        SECRET_HASH=base64.b64encode(signature(username + os.environ["CLIENT"])).decode(),
    )


def operators():
    return json.loads(os.environ["OPERATORS"])


def begin(email):
    # Return the same page for unknown addresses, without asking Cognito to mail them.
    email = email.strip().lower()
    session = ""
    if email in operators().values():
        answer = aws("cognito-idp").initiate_auth(
            ClientId=os.environ["CLIENT"],
            AuthFlow="USER_AUTH",
            AuthParameters=dict(auth_params(email), PREFERRED_CHALLENGE="EMAIL_OTP"),
        )
        if answer.get("ChallengeName") != "EMAIL_OTP":
            raise RuntimeError("Challenge unavailable")
        session = answer["Session"]
    payload = pack(json.dumps([email, session, int(time.time()) + 300]).encode())
    return cookie(CHALLENGE, payload + "." + pack(signature("login:" + payload)), 300)


def finish(value, code):
    payload, _, mac = value.partition(".")
    if not re.fullmatch(r"[0-9]{6,8}", code) or not hmac.compare_digest(
        mac.encode(), pack(signature("login:" + payload)).encode()
    ):
        return None
    email, session, expiry = json.loads(unpack(payload))
    if not session or expiry <= time.time() or email not in operators().values():
        return None
    try:
        answer = aws("cognito-idp").respond_to_auth_challenge(
            ClientId=os.environ["CLIENT"],
            ChallengeName="EMAIL_OTP",
            Session=session,
            ChallengeResponses=dict(auth_params(email), EMAIL_OTP_CODE=code),
        )
    except ClientError as exc:
        if exc.response["Error"]["Code"] in {
            "CodeMismatchException",
            "ExpiredCodeException",
            "NotAuthorizedException",
            "InvalidParameterException",
            "UserNotFoundException",
        }:
            return None
        raise
    result = answer.get("AuthenticationResult", {})
    actor = identify(result.get("AccessToken", ""))
    if actor and actor["email"] == email:
        return issue(result, actor)
    return None


def issue(tokens, actor):
    return [
        cookie(SESSION, tokens["AccessToken"], max(0, actor["expires_at"] - int(time.time()))),
        cookie(REFRESH, tokens["RefreshToken"], 30 * 86400),
    ]


def renew(value, previous=None):
    if not value:
        return None, []
    try:
        answer = aws("cognito-idp").get_tokens_from_refresh_token(
            ClientId=os.environ["CLIENT"], ClientSecret=secret().decode(), RefreshToken=value
        )
    except ClientError as exc:
        if exc.response["Error"]["Code"] in {
            "NotAuthorizedException",
            "RevokedTokenException",
            "RefreshTokenReuseException",
            "InvalidParameterException",
            "UserNotFoundException",
        }:
            return None, []
        raise
    result = answer["AuthenticationResult"]
    actor = identify(result["AccessToken"])
    if not actor or (previous and previous["email"] != actor["email"]):
        return None, []
    return actor, issue(result, actor)


def revoke(value):
    aws("cognito-idp").revoke_token(
        Token=value, ClientId=os.environ["CLIENT"], ClientSecret=secret().decode()
    )


def identify(token):
    # Cognito verifies the token and revocation. Pin issuer, app, subject AND
    # verified mailbox locally. A reassigned address does not inherit membership.
    try:
        _, payload, _ = token.split(".")
        claims = json.loads(unpack(payload))
        region = os.environ["AWS_REGION"]
        pool = os.environ["POOL"]
        exp = claims["exp"]
        sub = claims["sub"]
        if (
            claims["iss"] != f"https://cognito-idp.{region}.amazonaws.com/{pool}"
            or claims["client_id"] != os.environ["CLIENT"]
            or claims["token_use"] != "access"
            or type(exp) is not int
            or exp <= time.time()
            or not isinstance(sub, str)
            or sub not in operators()
        ):
            return None
    except (ValueError, KeyError, TypeError, RecursionError):
        return None
    try:
        info = aws("cognito-idp").get_user(AccessToken=token)
    except ClientError as exc:
        if exc.response["Error"]["Code"] in {
            "NotAuthorizedException",
            "UserNotFoundException",
            "InvalidParameterException",
        }:
            return None
        raise
    attrs = {a["Name"]: a["Value"] for a in info["UserAttributes"]}
    if (
        attrs.get("sub") != sub
        or attrs.get("email_verified") != "true"
        or attrs.get("email") != operators()[sub]
    ):
        return None
    return dict(
        method="cognito",
        role="operator",
        email=attrs["email"],
        tenant=os.environ["TENANT"],
        expires_at=exp,
    )
