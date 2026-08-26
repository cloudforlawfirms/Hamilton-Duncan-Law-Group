"""OAuth: exchange authorization code or refresh token for Clio access token."""

import requests
from dotenv import load_dotenv
import os

load_dotenv()
client_id = os.getenv("CLIENT_ID")
client_secret = os.getenv("CLIENT_SECRET")
redirect_uri = os.getenv("REDIRECT_URI")
authorization_code = os.getenv("AUTHORIZATION_CODE")
token_url = os.getenv("TOKEN_URL")


def get_access_token():
    response = requests.post(
        token_url,
        data={
            "grant_type": "authorization_code",
            "client_id": client_id,
            "client_secret": client_secret,
            "code": authorization_code,
            "redirect_uri": redirect_uri,
        },
    )
    print(response.status_code)
    print(response.text)


def refresh_access_token():
    """POST refresh_token grant; prints response."""
    refresh_token = os.getenv("REFRESH_TOKEN")

    response = requests.post(
        token_url,
        data={
            "grant_type": "refresh_token",
            "client_id": client_id,
            "client_secret": client_secret,
            "refresh_token": refresh_token,
        },
    )
    print(response.status_code)
    print(response.text)


if __name__ == "__main__":
    get_access_token()
