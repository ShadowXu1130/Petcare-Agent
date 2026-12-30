#!/usr/bin/env python3
"""Create a local P-256 VAPID key pair for Web Push."""

import base64
from pathlib import Path

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import ec

root = Path(__file__).resolve().parents[1]
key_path = root / "data" / "vapid_private.pem"
key_path.parent.mkdir(parents=True, exist_ok=True)
private_key = ec.generate_private_key(ec.SECP256R1())
key_path.write_bytes(
    private_key.private_bytes(
        encoding=serialization.Encoding.PEM,
        format=serialization.PrivateFormat.PKCS8,
        encryption_algorithm=serialization.NoEncryption(),
    )
)
key_path.chmod(0o600)
public_numbers = private_key.public_key().public_numbers()
public_bytes = (
    b"\x04"
    + public_numbers.x.to_bytes(32, "big")
    + public_numbers.y.to_bytes(32, "big")
)
public_key = base64.urlsafe_b64encode(public_bytes).rstrip(b"=").decode("ascii")

print(f"VAPID private key saved to: {key_path}")
print("Add these values to .env (replace the subject email):")
print(f"PETCARE_VAPID_PUBLIC_KEY={public_key}")
print("PETCARE_VAPID_PRIVATE_KEY_FILE=data/vapid_private.pem")
print("PETCARE_VAPID_SUBJECT=mailto:you@example.com")
