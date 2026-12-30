# Copyright (c) 2026 Hotglue
"""Acumatica target sink class, which handles writing streams."""

from __future__ import annotations

from hotglue_etl_exceptions import InvalidPayloadError

from target_acumatica.client import AcumaticaRecordSink


def _field_value(field: dict | str | None) -> str | None:
    """Return a field's value. A select value such as DocType compares by its ``id`` alone."""
    if isinstance(field, dict):
        field = field.get("value")
    if isinstance(field, dict):
        return field.get("id")
    return field


class DocumentSink(AcumaticaRecordSink):
    """A document with detail lines. Updates keep the existing lines instead of adding copies.

    Acumatica adds every detail line sent without an ``id`` as a new line, so on update each
    line without one takes the ``id`` of the existing line it matches on ``line_keys``. Only
    keys the payload line sets are compared. ``Type`` cannot change after creation, so it is
    dropped on update.
    """

    line_keys: tuple[str, ...] = ()

    @property
    def endpoint(self) -> str:
        return f"/{self.name}"

    def upsert_record(self, record: dict, context: dict) -> tuple[str | None, bool, dict]:
        if record.get("id"):
            record.pop("Type", None)
            if record.get("Details"):
                self._set_detail_ids(record)
        return super().upsert_record(record, context)

    def _line_matches(self, payload_line: dict, existing_line: dict) -> bool:
        keys = [key for key in self.line_keys if _field_value(payload_line.get(key)) is not None]
        return bool(keys) and all(
            _field_value(existing_line.get(key)) == _field_value(payload_line.get(key))
            for key in keys
        )

    def _set_detail_ids(self, record: dict) -> None:
        response = self.request_api(
            "GET",
            f"{self.endpoint}/{record['id']}",
            params={"$expand": "Details"},
        )
        existing = response.json()["Details"]
        used = {line["id"] for line in record["Details"] if line.get("id")}
        for line in record["Details"]:
            if line.get("id"):
                continue
            match = next(
                (
                    current
                    for current in existing
                    if current.get("id")
                    and current["id"] not in used
                    and self._line_matches(line, current)
                ),
                None,
            )
            if match is None:
                continue
            line["id"] = match["id"]
            used.add(match["id"])


class BillSink(DocumentSink):
    """Bills, and vendor credits sent as a Bill with Type ``ADR`` (Debit Adj.)."""

    name = "Bill"
    line_keys = ("InventoryID", "TransactionDescription")


class CashPurchaseSink(DocumentSink):
    """Cash purchases, used for card spend paid from a cash (card clearing) account."""

    name = "CashPurchase"
    line_keys = ("Inventory", "TransactionDescription")


class CheckSink(DocumentSink):
    """Vendor payments, and debit adjustments applied to bills (Type ``ADR``).

    Each detail line applies the document to one bill or credit. A line names that document
    by ``DocType`` and ``ReferenceNbr``, or by ``BillId`` (the Acumatica id from an earlier
    job's Bill snapshot) or ``BillExternalId`` (the externalId of a Bill written earlier in
    this job). The record itself can name the debit adjustment it applies the same way.
    Those are resolved by reading the bill.
    """

    name = "Check"
    line_keys = ("DocType", "ReferenceNbr")

    def preprocess_record(self, record: dict, context: dict) -> dict:
        reference = self._bill_reference(
            record.pop("BillId", None), record.pop("BillExternalId", None)
        )
        if reference:
            # A debit adjustment applied to bills is a Check of Type ADR identified by the
            # adjustment's own number. Any other Check has its own system-assigned number.
            if (record.get("Type") or {}).get("id") != "ADR" or reference["DocType"].get(
                "id"
            ) != "ADR":
                msg = "Only a Check of Type ADR can name the debit adjustment it applies"
                raise InvalidPayloadError(msg)
            record["ReferenceNbr"] = reference["ReferenceNbr"]
        for line in record.get("Details") or []:
            reference = self._bill_reference(
                line.pop("BillId", None), line.pop("BillExternalId", None)
            )
            if reference:
                line.update(reference)
        return super().preprocess_record(record, context)

    def _bill_reference(self, bill_id: str | None, external_id: str | None) -> dict | None:
        """Return the ``DocType`` and ``ReferenceNbr`` of a bill or credit named by id."""
        if not bill_id and not external_id:
            return None
        bill_id = bill_id or self._bill_id_written_this_job(external_id)
        if not bill_id:
            msg = f"Bill or vendor credit {external_id} is not in Acumatica yet"
            raise InvalidPayloadError(msg)
        bill = self.request_api(
            "GET", f"/Bill/{bill_id}", params={"$select": "Type,ReferenceNbr"}
        ).json()
        return {"DocType": bill["Type"]["value"], "ReferenceNbr": bill["ReferenceNbr"]["value"]}

    def _bill_id_written_this_job(self, external_id: str | None) -> str | None:
        if not external_id or not self._target.sink_exists("Bill"):
            return None
        bill_sink = self._target.get_sink("Bill")
        bookmarks = (bill_sink.latest_state or {}).get("bookmarks", {}).get("Bill", [])
        return next(
            (
                bookmark.get("id")
                for bookmark in bookmarks
                if bookmark.get("success") and bookmark.get("externalId") == external_id
            ),
            None,
        )


class FallbackSink(AcumaticaRecordSink):
    """Fallback sink implementation."""

    stream_name = "Fallback"

    @property
    def name(self) -> str:
        return self.stream_name

    @property
    def endpoint(self) -> str:
        return f"/{self.stream_name}"
