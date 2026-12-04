from unittest.mock import MagicMock

import pytest
import requests

from apps.messaging.sms.arkesel import ArkeselClient, to_arkesel_number
from apps.messaging.sms.base import SmsError


def _response(status: int, body=None):
    response = MagicMock()
    response.status_code = status
    if body is None:
        response.json.side_effect = ValueError("no json")
    else:
        response.json.return_value = body
    return response


def _client(*responses):
    session = MagicMock()
    session.post.side_effect = list(responses)
    return ArkeselClient(api_key="key-123", session=session), session


def test_number_format():
    assert to_arkesel_number("+233248135520") == "233248135520"


def test_sends_json_with_api_key_header():
    client, session = _client(
        _response(200, {"status": "success", "data": [{"recipient": "233248135520", "id": "abc"}]})
    )
    ids = client.send(sender="KenteEdu", message="Hello", recipients=["+233248135520"])

    assert ids == ["abc"]
    _, kwargs = session.post.call_args
    assert kwargs["json"] == {
        "sender": "KenteEdu",
        "message": "Hello",
        "recipients": ["233248135520"],
    }
    assert kwargs["headers"]["api-key"] == "key-123"
    assert "key-123" not in session.post.call_args.args[0]  # never in the URL


def test_splits_long_recipient_lists():
    ok = {"status": "success", "data": []}
    client, session = _client(_response(200, ok), _response(200, ok), _response(200, ok))
    numbers = [f"+23324{n:07d}" for n in range(250)]
    client.send(sender="KenteEdu", message="Hi", recipients=numbers)
    sizes = [len(call.kwargs["json"]["recipients"]) for call in session.post.call_args_list]
    assert sizes == [100, 100, 50]


@pytest.mark.parametrize("status", [400, 401, 402, 403, 422])
def test_client_errors_are_not_retried(status):
    client, _ = _client(_response(status, {"message": "nope"}))
    with pytest.raises(SmsError) as caught:
        client.send(sender="KenteEdu", message="Hi", recipients=["+233248135520"])
    assert caught.value.retryable is False
    assert caught.value.status_code == status


@pytest.mark.parametrize("status", [429, 500, 502, 503])
def test_outages_are_retried(status):
    client, _ = _client(_response(status))
    with pytest.raises(SmsError) as caught:
        client.send(sender="KenteEdu", message="Hi", recipients=["+233248135520"])
    assert caught.value.retryable is True


def test_network_errors_are_retried():
    session = MagicMock()
    session.post.side_effect = requests.ConnectionError("down")
    client = ArkeselClient(api_key="key", session=session)
    with pytest.raises(SmsError) as caught:
        client.send(sender="KenteEdu", message="Hi", recipients=["+233248135520"])
    assert caught.value.retryable is True


def test_non_success_status_in_body_is_an_error():
    client, _ = _client(_response(200, {"status": "error", "message": "Invalid sender"}))
    with pytest.raises(SmsError, match="Invalid sender"):
        client.send(sender="KenteEdu", message="Hi", recipients=["+233248135520"])


def test_sender_id_rules():
    client, _ = _client()
    with pytest.raises(SmsError):
        client.send(sender="", message="Hi", recipients=["+233248135520"])
    with pytest.raises(SmsError):
        client.send(sender="TwelveChars1", message="Hi", recipients=["+233248135520"])


def test_requires_api_key():
    with pytest.raises(ValueError):
        ArkeselClient(api_key="")


def test_balance_is_read_defensively():
    from apps.messaging.sms.arkesel import _balance_from, balance_url

    assert balance_url("https://sms.arkesel.com/api/v2/sms/send") == (
        "https://sms.arkesel.com/api/v2/clients/balance-details"
    )
    assert _balance_from({"status": "success", "data": {"sms_balance": "4,210"}}) == 4210
    assert _balance_from({"data": {"balance": 12.0}}) == 12
    assert _balance_from({"data": "nope"}) is None
    assert _balance_from(None) is None
