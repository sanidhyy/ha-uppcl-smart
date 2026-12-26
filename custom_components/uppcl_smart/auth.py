"""UPPCL SMART password login, adapted from Bijli Saathi's shared API client."""

from __future__ import annotations

import base64
import hashlib
import json
import secrets
import time
from typing import Any

from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import padding, rsa
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

# UPPCL's published production key for wrapping the client session key.
UPPCL_SEAL_PUBLIC_KEY = (
    "MIIBIjANBgkqhkiG9w0BAQEFAAOCAQ8AMIIBCgKCAQEA4tUP/Y8AORlBkw4dNyHFa3nG"
    "67eWC86qtURhu+Ec43H/ovn+TZMC9IGO4EStSR3U/3cGImsLp4ZtHLKgwX6QwjgA2o5S"
    "QRadBsiQp3tP4cOadfNBMVxrlG1FDHqlqlu470acKQ6NNKKLFsInao2YGoXcJ9yTLHVT"
    "eT4x1RbAtEubeNhCgEjoBVHufItQmGRLiS9J0H4dlCXmR9SjjI17O6u6uODk5ph+GvQt"
    "DnCuGt8XEIMjuOu2Q65RTiG1OH7NhIM99Oe3KoBwno/9XUgxlvE/64ReRcAAFabrhuAH"
    "GyHBA5+wjT5TXcYY5d0z5s8ZRM4ce7uC57wBYOJX9XuBEQIDAQAB"
)


def solve_altcha(challenge: dict[str, Any]) -> str:
    """Complete one UPPCL-supplied ALTCHA challenge."""
    algorithm = challenge["algorithm"]
    challenge_hash = challenge["challenge"]
    salt = challenge["salt"]
    signature = challenge["signature"]
    maxnumber = challenge.get("maxnumber")
    if maxnumber is None:
        maxnumber = 100_000
    if (
        algorithm != "SHA-256"
        or not isinstance(challenge_hash, str)
        or not isinstance(salt, str)
        or not isinstance(signature, str)
        or type(maxnumber) is not int
        or maxnumber < 0
    ):
        raise ValueError("Invalid ALTCHA challenge")

    target = bytes.fromhex(challenge_hash)
    if len(target) != hashlib.sha256().digest_size:
        raise ValueError("Invalid ALTCHA challenge digest")

    started = time.monotonic()
    for number in range(maxnumber + 1):
        if hashlib.sha256(f"{salt}{number}".encode()).digest() == target:
            proof = {
                "algorithm": algorithm,
                "challenge": challenge_hash,
                "number": number,
                "salt": salt,
                "signature": signature,
                "took": int((time.monotonic() - started) * 1000),
            }
            return base64.b64encode(json.dumps(proof).encode()).decode("ascii")
    raise ValueError("ALTCHA challenge could not be completed")


def new_seal_key() -> tuple[str, bytes, str]:
    """Create a session key and wrap it with UPPCL's public key."""
    public_key = serialization.load_der_public_key(
        base64.b64decode(UPPCL_SEAL_PUBLIC_KEY)
    )
    if not isinstance(public_key, rsa.RSAPublicKey):
        raise ValueError("UPPCL sealing key is not an RSA public key")
    key = AESGCM.generate_key(bit_length=256)
    wrapped = public_key.encrypt(
        key,
        padding.OAEP(
            mgf=padding.MGF1(hashes.SHA256()),
            algorithm=hashes.SHA256(),
            label=None,
        ),
    )
    return secrets.token_hex(16), key, base64.b64encode(wrapped).decode("ascii")


def seal_body(key: bytes, body: dict[str, str]) -> dict[str, str]:
    """Encrypt a request body using UPPCL's sealed JSON format."""
    iv = secrets.token_bytes(12)
    payload = AESGCM(key).encrypt(iv, json.dumps(body).encode(), None)
    return {
        "payload": base64.urlsafe_b64encode(payload).decode("ascii").rstrip("="),
        "iv": base64.urlsafe_b64encode(iv).decode("ascii").rstrip("="),
    }
