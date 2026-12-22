# © 2026 Westfield Innovations LLC. Patent Pending.
# U.S. App. No. 19/739,419 | 63/953,563 | 63/953,842
# MODIFICATION PROHIBITED. USE AS SHIPPED.

"""Recovery secrets: ``<label>-XXXX-...-XXXX``, 130 random bits and two check characters."""

from __future__ import annotations

import hashlib
import re
import secrets

from pdm_memory.io.backup_errors import RecoverySecretError

_ALPHABET = "0123456789ABCDEFGHJKMNPQRSTVWXYZ"  # Crockford base32
_BODY_LENGTH = 26
_LENGTH = _BODY_LENGTH + 2
_LOOKALIKES = str.maketrans("OIL", "011")


def _checked_label(label: str) -> str:
    if not re.fullmatch(r"[A-Z]{2,8}", label):
        raise ValueError("a secret label is 2 to 8 letters A to Z")
    return label


def _check_characters(label: str, body: str) -> str:
    digest = hashlib.sha256(f"{label}:{body}".encode("ascii")).digest()
    value = int.from_bytes(digest[:2], "big") >> 6
    return _ALPHABET[value >> 5] + _ALPHABET[value & 31]


def _canonical(label: str, characters: str) -> str:
    groups = [characters[start : start + 4] for start in range(0, len(characters), 4)]
    return "-".join([label, *groups])


def new_recovery_secret(*, label: str = "PDM") -> str:
    label = _checked_label(label)
    body = "".join(secrets.choice(_ALPHABET) for _ in range(_BODY_LENGTH))
    return _canonical(label, body + _check_characters(label, body))


def normalize_recovery_secret(text: str, *, label: str = "PDM") -> str:
    """The canonical form of a typed secret, or ``RecoverySecretError``."""
    label = _checked_label(label)
    characters = "".join(text.upper().split()).replace("-", "")
    if characters.startswith(label) and len(characters) == len(label) + _LENGTH:
        characters = characters[len(label) :]
    characters = characters.translate(_LOOKALIKES)
    body = characters[:_BODY_LENGTH]
    if (
        len(characters) != _LENGTH
        or not set(characters) <= set(_ALPHABET)
        or characters[_BODY_LENGTH:] != _check_characters(label, body)
    ):
        raise RecoverySecretError(
            f"That is not a {label} recovery secret. Check for a mistyped character."
        )
    return _canonical(label, characters)
