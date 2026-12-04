from datetime import date
from types import SimpleNamespace

from apps.messaging.gsm import sms_length, to_gsm
from apps.onboarding.messages import confirmation_sms, first_name, next_contact_sentence


def _request(**overrides):
    values = {
        "reference": "REQ-2026-0148",
        "school_name": "Northbridge International School",
        "contact_name": "Ama Owusu",
        "contact_phone": "+233244123456",
        "contact_email": "ama.owusu@northbridge.edu.gh",
        "contact_method": "phone",
        "preferred_date": date(2026, 12, 1),
        "preferred_time": "morning",
    }
    values.update(overrides)
    return SimpleNamespace(**values)


def test_sentence_matches_the_website():
    assert (
        next_contact_sentence(_request())
        == "will call you on 024 412 3456 on Tuesday 1 December, in the morning"
    )


def test_sentence_without_a_date():
    sentence = next_contact_sentence(_request(preferred_date=None))
    assert sentence == "will call you on 024 412 3456 within one working day"


def test_sentence_for_visits_and_online_demos():
    assert next_contact_sentence(_request(contact_method="visit")).endswith(
        "to arrange a visit to your school"
    )
    assert next_contact_sentence(_request(contact_method="online", preferred_time="afternoon")) == (
        "will email ama.owusu@northbridge.edu.gh on Tuesday 1 December, in the afternoon "
        "with a link for your online demo"
    )


def test_first_name_keeps_titles_readable():
    assert first_name("Ama Owusu") == "Ama"
    assert first_name("Mrs. Josephine Ankrah") == "Mrs. Ankrah"
    assert first_name("Dr Kofi Mensah") == "Dr Mensah"
    assert first_name("") == ""


def test_confirmation_sms_is_one_gsm_message():
    text = to_gsm(confirmation_sms(_request(), product_name="KenteEdu"))
    assert text == (
        "KenteEdu: Thank you, Ama. Request received for Northbridge International School, "
        "ref REQ-2026-0148. We'll call you on Tue 1 Dec (morning)."
    )
    length = sms_length(text)
    assert length.encoding == "GSM-7"
    assert length.parts == 1


def test_every_sms_variant_fits_one_message_for_a_typical_school_name():
    for method in ("phone", "visit", "online"):
        for day in (None, date(2026, 12, 30)):
            request = _request(
                contact_method=method, preferred_date=day, preferred_time="afternoon"
            )
            text = to_gsm(confirmation_sms(request, product_name="KenteEdu"))
            assert sms_length(text).parts == 1, text
