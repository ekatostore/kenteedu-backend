from apps.messaging.gsm import sms_length, to_gsm


def test_plain_text_is_gsm7():
    length = sms_length("Hello, your child Efua is in school today.")
    assert length.encoding == "GSM-7"
    assert length.parts == 1


def test_160_characters_fit_one_sms_and_161_need_two():
    assert sms_length("a" * 160).parts == 1
    assert sms_length("a" * 161).parts == 2
    assert sms_length("a" * 306).parts == 2
    assert sms_length("a" * 307).parts == 3


def test_extended_characters_count_double():
    assert sms_length("€").characters == 2


def test_cedi_sign_and_curly_quotes_force_ucs2():
    assert sms_length("Fees: ₵450").encoding == "UCS-2"
    assert sms_length("We’ve").encoding == "UCS-2"
    assert sms_length("a" * 71).parts == 1  # still GSM
    assert sms_length("’" + "a" * 70).parts == 2


def test_to_gsm_swaps_typographic_characters():
    text = to_gsm("We’ve got it — fees are ₵450 “paid”…")
    assert text == 'We\'ve got it - fees are GHS 450 "paid"...'
    assert sms_length(text).encoding == "GSM-7"


def test_to_gsm_leaves_names_alone():
    assert to_gsm("Kwabena Ọlá") == "Kwabena Ọlá"
