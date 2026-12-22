import re

import pytest

from pdm_memory.io.backup_errors import RecoverySecretError
from pdm_memory.io.recovery_secret import new_recovery_secret, normalize_recovery_secret

KNOWN = "PDM-0123-4567-89AB-CDEF-GHJK-MNPQ-RSSA"
KNOWN_STORE_KEY = "PDMKEY-0123-4567-89AB-CDEF-GHJK-MNPQ-RS4S"


def test_a_backup_secret_has_the_documented_shape_and_reads_back():
    secret = new_recovery_secret()
    assert re.fullmatch(r"PDM(-[0-9A-HJKMNP-TV-Z]{4}){7}", secret)
    assert normalize_recovery_secret(secret) == secret
    assert len({new_recovery_secret() for _ in range(100)}) == 100


@pytest.mark.parametrize(
    "typed",
    [
        KNOWN,
        KNOWN.lower(),
        KNOWN.replace("-", " "),
        KNOWN.replace("-", ""),
        KNOWN[4:],
        f"  {KNOWN}\n",
        KNOWN.replace("0123", "OI23"),
        KNOWN.replace("0123", "ol23"),
    ],
)
def test_tolerant_input_gives_the_canonical_backup_secret(typed):
    assert normalize_recovery_secret(typed) == KNOWN


@pytest.mark.parametrize(
    "typed",
    [
        "",
        "correct horse battery staple",
        KNOWN[:-1],
        KNOWN + "0",
        KNOWN[:-1] + "B",
        KNOWN.replace("0123", "1023"),
        KNOWN_STORE_KEY,
        KNOWN_STORE_KEY[7:],
    ],
)
def test_a_mistyped_or_foreign_backup_secret_is_refused_without_repeating_it(typed):
    with pytest.raises(RecoverySecretError) as caught:
        normalize_recovery_secret(typed)
    assert caught.value.code == "secret_malformed"
    assert not typed or typed not in str(caught.value)


def test_a_label_names_another_kind_of_secret():
    assert (
        normalize_recovery_secret(KNOWN_STORE_KEY.lower(), label="PDMKEY")
        == KNOWN_STORE_KEY
    )
    with pytest.raises(RecoverySecretError):
        normalize_recovery_secret(KNOWN[4:], label="PDMKEY")  # right shape, wrong kind


@pytest.mark.parametrize("label", ["", "K", "TOOLONGXX", "K1", "key"])
def test_a_bad_label_is_a_programming_error(label):
    with pytest.raises(ValueError):
        new_recovery_secret(label=label)


@pytest.mark.parametrize(
    "typed",
    [
        KNOWN_STORE_KEY,
        KNOWN_STORE_KEY.lower(),
        KNOWN_STORE_KEY.replace("-", " "),
        KNOWN_STORE_KEY.replace("-", ""),
        KNOWN_STORE_KEY.removeprefix("PDMKEY-"),
        f"  {KNOWN_STORE_KEY}\n",
        KNOWN_STORE_KEY.replace("0123", "OI23"),
        KNOWN_STORE_KEY.replace("0123", "ol23"),
    ],
)
def test_a_memory_key_is_read_as_people_type_it(typed):
    assert normalize_recovery_secret(typed, label="PDMKEY") == KNOWN_STORE_KEY


@pytest.mark.parametrize(
    "typed",
    [
        "",
        "PDMKEY",
        KNOWN_STORE_KEY[:-1],
        KNOWN_STORE_KEY + "0",
        KNOWN_STORE_KEY.replace("4567", "4576"),
        KNOWN_STORE_KEY.replace("4567", "456U"),
        KNOWN_STORE_KEY.replace("PDMKEY", "PDM"),
    ],
)
def test_a_mistyped_memory_key_is_refused_without_repeating_it(typed):
    with pytest.raises(RecoverySecretError) as caught:
        normalize_recovery_secret(typed, label="PDMKEY")
    assert "4567" not in str(caught.value) and "89AB" not in str(caught.value)
