import base64

import pytest

from apps.console import totp

# RFC 6238 appendix B: the SHA-1 secret is the ASCII string "12345678901234567890".
RFC_SECRET = base64.b32encode(b"12345678901234567890").decode()


@pytest.mark.parametrize(
    ("timestamp", "expected"),
    [
        (59, "94287082"),
        (1111111109, "07081804"),
        (1111111111, "14050471"),
        (1234567890, "89005924"),
        (2000000000, "69279037"),
        (20000000000, "65353130"),
    ],
)
def test_rfc_6238_vectors(timestamp, expected):
    assert totp.code_at_step(RFC_SECRET, totp.step_at(timestamp), digits=8) == expected


def test_six_digit_codes_are_the_last_six_digits():
    assert totp.code_at_step(RFC_SECRET, totp.step_at(59)) == "287082"


def test_verify_accepts_the_current_code_and_one_step_of_drift():
    now = 1_700_000_000.0
    step = totp.step_at(now)
    assert totp.verify(RFC_SECRET, totp.code_at_step(RFC_SECRET, step), now=now) == step
    previous = totp.code_at_step(RFC_SECRET, step - 1)
    assert totp.verify(RFC_SECRET, previous, now=now) == step - 1
    too_old = totp.code_at_step(RFC_SECRET, step - 2)
    assert totp.verify(RFC_SECRET, too_old, now=now) is None


def test_codes_cannot_be_replayed():
    now = 1_700_000_000.0
    step = totp.step_at(now)
    code = totp.code_at_step(RFC_SECRET, step)
    assert totp.verify(RFC_SECRET, code, now=now, last_used_step=step) is None
    assert totp.verify(RFC_SECRET, code, now=now, last_used_step=step - 1) == step


def test_spaces_and_dashes_are_ignored_but_other_input_is_rejected():
    now = 1_700_000_000.0
    code = totp.code_at_step(RFC_SECRET, totp.step_at(now))
    assert totp.verify(RFC_SECRET, f"{code[:3]} {code[3:]}", now=now) is not None
    assert totp.verify(RFC_SECRET, f"{code[:3]}-{code[3:]}", now=now) is not None
    assert totp.verify(RFC_SECRET, "12345", now=now) is None
    assert totp.verify(RFC_SECRET, "abcdef", now=now) is None
    assert totp.verify("", code, now=now) is None


def test_new_secrets_are_random_base32():
    first, second = totp.new_secret(), totp.new_secret()
    assert first != second
    assert len(base64.b32decode(first + "=" * (-len(first) % 8))) == 20


def test_provisioning_uri():
    uri = totp.provisioning_uri("JBSWY3DPEHPK3PXP", account="ama@kenteedu.com", issuer="KenteEdu")
    assert uri.startswith("otpauth://totp/KenteEdu%3Aama%40kenteedu.com?")
    assert "secret=JBSWY3DPEHPK3PXP" in uri
    assert "issuer=KenteEdu" in uri
    assert "period=30" in uri
