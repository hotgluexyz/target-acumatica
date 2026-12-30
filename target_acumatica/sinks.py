# Copyright (c) 2026 Hotglue
"""Acumatica target sink class, which handles writing streams."""

from __future__ import annotations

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
    """Vendor payments. Each detail line applies the payment to one bill or credit."""

    name = "Check"
    line_keys = ("DocType", "ReferenceNbr")


class FallbackSink(AcumaticaRecordSink):
    """Fallback sink implementation."""

    stream_name = "Fallback"

    @property
    def name(self) -> str:
        return self.stream_name

    @property
    def endpoint(self) -> str:
        return f"/{self.stream_name}"
