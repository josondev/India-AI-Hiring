"""Typed response models for the verified subset of the Dellivery TMS API."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Mapping


class TmsProtocolError(ValueError):
    """Raised when a TMS response does not match the observed API contract."""


def _object(value: Any, label: str) -> Mapping[str, Any]:
    if not isinstance(value, Mapping):
        raise TmsProtocolError(f"{label} must be an object")
    return value


def _string(value: Any, label: str) -> str:
    if not isinstance(value, str):
        raise TmsProtocolError(f"{label} must be a string")
    return value


def _optional_string(value: Any, label: str) -> str | None:
    if value is None:
        return None
    return _string(value, label)


def _integer(value: Any, label: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise TmsProtocolError(f"{label} must be an integer")
    return value


def _boolean(value: Any, label: str) -> bool:
    if not isinstance(value, bool):
        raise TmsProtocolError(f"{label} must be a boolean")
    return value


@dataclass(frozen=True, repr=False)
class Customer:
    name: str
    phone: str
    preferred_language: str | None

    @classmethod
    def from_dict(cls, value: Any) -> Customer:
        data = _object(value, "customer")
        return cls(
            name=_string(data.get("name"), "customer.name"),
            phone=_string(data.get("phone"), "customer.phone"),
            preferred_language=_optional_string(
                data.get("preferred_language"), "customer.preferred_language"
            ),
        )


@dataclass(frozen=True, repr=False)
class Address:
    line1: str
    city: str
    pincode: str
    landmark: str | None = None

    @classmethod
    def from_dict(cls, value: Any) -> Address:
        data = _object(value, "address")
        return cls(
            line1=_string(data.get("line1"), "address.line1"),
            city=_string(data.get("city"), "address.city"),
            pincode=_string(data.get("pincode"), "address.pincode"),
            landmark=_optional_string(data.get("landmark"), "address.landmark"),
        )


@dataclass(frozen=True, repr=False)
class ShipmentItem:
    sku: str
    name: str
    qty: int

    @classmethod
    def from_dict(cls, value: Any) -> ShipmentItem:
        data = _object(value, "item")
        return cls(
            sku=_string(data.get("sku"), "item.sku"),
            name=_string(data.get("name"), "item.name"),
            qty=_integer(data.get("qty"), "item.qty"),
        )


@dataclass(frozen=True, repr=False)
class NdrEvent:
    ndr_id: str
    awb: str
    brand: str
    reason_code: str
    courier_remark: str
    attempt_no: int
    attempted_at: str
    payment_mode: str
    cod_amount: int
    customer: Customer
    address: Address
    items: tuple[ShipmentItem, ...]
    status: str | None = None

    @classmethod
    def from_dict(cls, value: Any) -> NdrEvent:
        data = _object(value, "NDR event")
        raw_items = data.get("items")
        if not isinstance(raw_items, list):
            raise TmsProtocolError("NDR event.items must be an array")
        return cls(
            ndr_id=_string(data.get("ndr_id"), "NDR event.ndr_id"),
            awb=_string(data.get("awb"), "NDR event.awb"),
            brand=_string(data.get("brand"), "NDR event.brand"),
            reason_code=_string(data.get("reason_code"), "NDR event.reason_code"),
            courier_remark=_string(
                data.get("courier_remark"), "NDR event.courier_remark"
            ),
            attempt_no=_integer(data.get("attempt_no"), "NDR event.attempt_no"),
            attempted_at=_string(data.get("attempted_at"), "NDR event.attempted_at"),
            payment_mode=_string(data.get("payment_mode"), "NDR event.payment_mode"),
            cod_amount=_integer(data.get("cod_amount"), "NDR event.cod_amount"),
            customer=Customer.from_dict(data.get("customer")),
            address=Address.from_dict(data.get("address")),
            items=tuple(ShipmentItem.from_dict(item) for item in raw_items),
            status=_optional_string(data.get("status"), "NDR event.status"),
        )


@dataclass(frozen=True, repr=False)
class NdrPage:
    data: tuple[NdrEvent, ...]
    page: int
    per_page: int
    total: int
    next_page: int | None

    @classmethod
    def from_dict(cls, value: Any) -> NdrPage:
        data = _object(value, "NDR page")
        raw_rows = data.get("data")
        if not isinstance(raw_rows, list):
            raise TmsProtocolError("NDR page.data must be an array")
        next_page = data.get("next_page")
        if next_page is not None:
            next_page = _integer(next_page, "NDR page.next_page")
        return cls(
            data=tuple(NdrEvent.from_dict(row) for row in raw_rows),
            page=_integer(data.get("page"), "NDR page.page"),
            per_page=_integer(data.get("per_page"), "NDR page.per_page"),
            total=_integer(data.get("total"), "NDR page.total"),
            next_page=next_page,
        )


@dataclass(frozen=True, repr=False)
class TimelineEntry:
    at: str
    event: str
    detail: str

    @classmethod
    def from_dict(cls, value: Any) -> TimelineEntry:
        data = _object(value, "timeline entry")
        return cls(
            at=_string(data.get("at"), "timeline entry.at"),
            event=_string(data.get("event"), "timeline entry.event"),
            detail=_string(data.get("detail"), "timeline entry.detail"),
        )


@dataclass(frozen=True, repr=False)
class NextAttempt:
    date: str
    slot: str

    @classmethod
    def from_dict(cls, value: Any) -> NextAttempt:
        data = _object(value, "next_attempt")
        return cls(
            date=_string(data.get("date"), "next_attempt.date"),
            slot=_string(data.get("slot"), "next_attempt.slot"),
        )


@dataclass(frozen=True, repr=False)
class Shipment:
    awb: str
    brand: str
    status: str
    payment_mode: str
    cod_amount: int
    address: Address
    next_attempt: NextAttempt | None
    opted_out: bool
    timeline: tuple[TimelineEntry, ...]

    @classmethod
    def from_dict(cls, value: Any) -> Shipment:
        data = _object(value, "shipment")
        raw_timeline = data.get("timeline")
        if not isinstance(raw_timeline, list):
            raise TmsProtocolError("shipment.timeline must be an array")
        next_attempt = data.get("next_attempt")
        return cls(
            awb=_string(data.get("awb"), "shipment.awb"),
            brand=_string(data.get("brand"), "shipment.brand"),
            status=_string(data.get("status"), "shipment.status"),
            payment_mode=_string(data.get("payment_mode"), "shipment.payment_mode"),
            cod_amount=_integer(data.get("cod_amount"), "shipment.cod_amount"),
            address=Address.from_dict(data.get("address")),
            next_attempt=(
                None if next_attempt is None else NextAttempt.from_dict(next_attempt)
            ),
            opted_out=_boolean(data.get("opted_out"), "shipment.opted_out"),
            timeline=tuple(
                TimelineEntry.from_dict(entry) for entry in raw_timeline
            ),
        )


@dataclass(frozen=True)
class PincodeServiceability:
    pincode: str
    valid: bool
    serviceable: bool

    @classmethod
    def from_dict(cls, value: Any) -> PincodeServiceability:
        data = _object(value, "pincode response")
        return cls(
            pincode=_string(data.get("pincode"), "pincode response.pincode"),
            valid=_boolean(data.get("valid"), "pincode response.valid"),
            serviceable=_boolean(
                data.get("serviceable"), "pincode response.serviceable"
            ),
        )


@dataclass(frozen=True, repr=False)
class TmsWriteResult:
    """Common observed write fields plus the unmodified response for later schemas."""

    awb: str | None
    status: str | None
    response: Mapping[str, Any] = field(repr=False)

    @classmethod
    def from_dict(cls, value: Any) -> TmsWriteResult:
        data = _object(value, "write response")
        return cls(
            awb=_optional_string(data.get("awb"), "write response.awb"),
            status=_optional_string(data.get("status"), "write response.status"),
            response=dict(data),
        )
