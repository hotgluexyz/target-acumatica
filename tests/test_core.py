# Copyright (c) 2026 Hotglue
"""Tests for target-acumatica request handling."""

from __future__ import annotations

import json
import time
from unittest import mock

import pytest
import requests
from hotglue_etl_exceptions import InvalidCredentialsError, InvalidPayloadError
from hotglue_singer_sdk.exceptions import RetriableAPIError

from target_acumatica.sinks import BillSink, CheckSink
from target_acumatica.target import TargetAcumatica

CONFIG = {
    "api_url": "http://acumatica.test/Site/",
    "client_id": "client",
    "client_secret": "secret",
    "refresh_token": "refresh",
    "access_token": "access",
    "expires_in": 4102444800,
}

# Trimmed from a real 422 for PUT /Bill with an unknown vendor.
UNKNOWN_VENDOR_BODY = {
    "id": "00000000-0000-0000-0000-000000000000",
    "error": "Error: The provided value 'NOSUCHVENDOR' does not match the required input mask.",
    "Type": {"value": "Bill"},
    "Vendor": {
        "value": "NOSUCHVENDOR",
        "error": "Error: The provided value 'NOSUCHVENDOR' does not match the required input mask.",
    },
    "Details": [{"Account": {"value": "99999", "error": "Account '99999' cannot be found."}}],
}


def make_sink(config: dict | None = None) -> BillSink:
    """Build a Bill sink for the given config overrides."""
    target = TargetAcumatica(config={**CONFIG, **(config or {})}, validate_config=False)
    return BillSink(target, "Bill", {"properties": {}}, None)


def make_response(status: int, body: object) -> requests.Response:
    """Build a failed response for a Bill PUT."""
    response = requests.Response()
    response.status_code = status
    response._content = (  # noqa: SLF001
        json.dumps(body).encode() if not isinstance(body, str) else body.encode()
    )
    response.url = "http://acumatica.test/Site/entity/Default/26.200.001/Bill?$expand=Details"
    response.request = requests.Request("PUT", response.url).prepare()
    return response


def test_validation_errors_name_each_field() -> None:
    """A 422 lists each invalid field with Acumatica's message."""
    with pytest.raises(InvalidPayloadError) as error:
        make_sink().validate_response(make_response(422, UNKNOWN_VENDOR_BODY))
    assert str(error.value) == (
        "Acumatica returned 422 for PUT Default/26.200.001/Bill: "
        "Vendor: The provided value 'NOSUCHVENDOR' does not match the required input mask.; "
        "Details[0].Account: Account '99999' cannot be found."
    )


@pytest.mark.parametrize(
    ("status", "body", "exception", "detail"),
    [
        (401, "", InvalidCredentialsError, "401 for PUT"),
        (
            400,
            {"message": "The request is invalid.", "modelState": {"": ["Bad input"]}},
            InvalidPayloadError,
            ": Bad input",
        ),
        (404, {"message": "Entity Bills not found"}, InvalidPayloadError, "Entity Bills not found"),
        (429, "Too many requests", RetriableAPIError, "Too many requests"),
        (
            500,
            {"exceptionMessage": "The document is out of balance."},
            RetriableAPIError,
            "out of balance",
        ),
    ],
)
def test_failures_are_classified(
    status: int, body: object, exception: type[Exception], detail: str
) -> None:
    """Auth, payload and transient failures raise the matching error."""
    with pytest.raises(exception, match=detail):
        make_sink().validate_response(make_response(status, body))


def test_configured_endpoint_version_skips_lookup() -> None:
    """A pinned endpoint version is used without asking the instance."""
    with mock.patch("target_acumatica.client.requests.get") as get:
        sink = make_sink({"endpoint_version": "24.200.001"})
        assert sink.base_url == "http://acumatica.test/Site/entity/Default/24.200.001"
    get.assert_not_called()


@pytest.mark.parametrize(("seconds_left", "refreshes"), [(3600, False), (60, True)])
def test_stored_access_token_is_reused_until_near_expiry(
    seconds_left: int, *, refreshes: bool
) -> None:
    """A fresh run must not rotate the single-use refresh token while the token is valid."""
    sink = make_sink({"expires_in": int(time.time()) + seconds_left})
    with mock.patch.object(type(sink.authenticator), "update_access_token") as refresh:
        headers = sink.authenticator.auth_headers
    assert refresh.called is refreshes
    assert headers == {"Authorization": "Bearer access"}


def test_branch_header_only_when_configured() -> None:
    """PX-CbApiBranch is sent only when a branch is configured."""
    assert make_sink({"branch": "PRODWHOLE"}).http_headers == {"PX-CbApiBranch": "PRODWHOLE"}
    assert "PX-CbApiBranch" not in make_sink().http_headers


def test_check_names_bills_written_earlier_in_the_job() -> None:
    """A Check line naming a bill by externalId uses the id the Bill sink just wrote."""
    target = TargetAcumatica(config=CONFIG, validate_config=False)
    bill_sink = target.add_sink("Bill", {"properties": {}}, None)
    bill_sink.latest_state = {
        "bookmarks": {
            "Bill": [
                {"success": False, "externalId": "ab-bill"},
                {"success": True, "externalId": "ab-other", "id": "other-guid"},
                {"success": True, "externalId": "ab-bill", "id": "bill-guid"},
            ]
        }
    }
    check_sink = CheckSink(target, "Check", {"properties": {}}, None)
    bill = {"Type": {"value": {"id": "ADR"}}, "ReferenceNbr": {"value": "006507"}}
    with mock.patch.object(CheckSink, "request_api") as request_api:
        request_api.return_value.json.return_value = bill
        record = check_sink.preprocess_record(
            {"Details": [{"BillExternalId": "ab-bill", "AmountPaid": 10}]}, {}
        )
    assert request_api.call_args.args[:2] == ("GET", "/Bill/bill-guid")
    assert record["Details"] == [
        {
            "AmountPaid": {"value": 10},
            "DocType": {"value": {"id": "ADR"}},
            "ReferenceNbr": {"value": "006507"},
        }
    ]
    with pytest.raises(InvalidPayloadError, match="ab-missing is not in Acumatica yet"):
        check_sink.preprocess_record({"Details": [{"BillExternalId": "ab-missing"}]}, {})


@pytest.mark.parametrize(
    ("check_type", "credit_type", "error"),
    [("ADR", "ADR", None), ("CHK", "ADR", "Only a Check of Type ADR"), ("ADR", "INV", "Only")],
)
def test_only_adr_checks_take_the_credit_number(
    check_type: str, credit_type: str, error: str | None
) -> None:
    """A credit application is numbered after its credit; no other Check takes a bill's number."""
    target = TargetAcumatica(config=CONFIG, validate_config=False)
    check_sink = CheckSink(target, "Check", {"properties": {}}, None)
    credit = {"Type": {"value": {"id": credit_type}}, "ReferenceNbr": {"value": "006507"}}
    record = {"Type": {"id": check_type}, "BillId": "credit-guid", "Details": []}
    with mock.patch.object(CheckSink, "request_api") as request_api:
        request_api.return_value.json.return_value = credit
        if error:
            with pytest.raises(InvalidPayloadError, match=error):
                check_sink.preprocess_record(record, {})
            return
        record = check_sink.preprocess_record(record, {})
    assert record["ReferenceNbr"] == {"value": "006507"}
