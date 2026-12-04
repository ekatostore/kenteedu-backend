import pytest

from apps.core.crypto import DecryptionError, FieldCipher
from apps.core.csvexport import csv_rows, safe_cell
from apps.core.ipmask import mask_ip
from apps.core.tokens import hash_token, new_token, token_matches


def test_cipher_round_trip_and_randomised_output():
    cipher = FieldCipher("a-long-random-key")
    first = cipher.encrypt("JBSWY3DPEHPK3PXP")
    assert cipher.decrypt(first) == "JBSWY3DPEHPK3PXP"
    assert cipher.encrypt("JBSWY3DPEHPK3PXP") != first  # random IV


def test_cipher_rotation_keeps_old_data_readable():
    old = FieldCipher("old-key")
    token = old.encrypt("secret")
    rotated = FieldCipher("new-key", ["old-key"])
    assert rotated.decrypt(token) == "secret"
    new_token_value = rotated.rotate(token)
    assert FieldCipher("new-key").decrypt(new_token_value) == "secret"


def test_wrong_key_or_tampering_fails_loudly():
    token = FieldCipher("key-one").encrypt("secret")
    with pytest.raises(DecryptionError):
        FieldCipher("key-two").decrypt(token)
    with pytest.raises(DecryptionError):
        FieldCipher("key-one").decrypt(token[:-4] + "AAAA")


def test_tokens_are_long_random_and_stored_as_hashes():
    token = new_token()
    assert len(token) >= 43
    assert token != new_token()
    digest = hash_token(token)
    assert len(digest) == 64 and token not in digest
    assert token_matches(token, digest)
    assert not token_matches(token + "x", digest)


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        ("41.66.12.7", "41.66.x.x"),
        ("2c0f:f4c0:1:2::5", "2c0f:f4c0:x:x:x:x:x:x"),
        ("", ""),
        (None, ""),
        ("nonsense", ""),
    ],
)
def test_mask_ip(value, expected):
    assert mask_ip(value) == expected


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        ('=HYPERLINK("http://evil")', '\'=HYPERLINK("http://evil")'),
        ("+233244123456", "'+233244123456"),
        ("-1", "'-1"),
        ("@SUM(A1)", "'@SUM(A1)"),
        ("Accra Grace Academy", "Accra Grace Academy"),
        (None, ""),
        (42, "42"),
    ],
)
def test_safe_cell(value, expected):
    assert safe_cell(value) == expected


def test_csv_rows_streams_with_bom_and_escapes():
    lines = list(csv_rows(["School", "Phone"], [["Ọlá, Ltd", "+233244123456"]]))
    assert lines[0] == "﻿"
    assert lines[1] == "School,Phone\r\n"
    assert lines[2] == '"Ọlá, Ltd",\'+233244123456\r\n'
