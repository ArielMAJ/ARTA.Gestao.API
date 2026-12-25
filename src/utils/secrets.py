import hashlib
import secrets


def new_secret(prefix: str = "") -> tuple[str, str]:
    """The secret, which only the person gets, and its hash, which is what is kept."""
    secret = prefix + secrets.token_urlsafe(32)
    return secret, hash_of(secret)


def hash_of(secret: str) -> str:
    """Enough for what is long and random"""
    return hashlib.sha256(secret.encode()).hexdigest()
