"""Prints a new random value for SHIRONO_SECRET_KEY."""

import secrets

if __name__ == "__main__":
    print(secrets.token_urlsafe(48))
