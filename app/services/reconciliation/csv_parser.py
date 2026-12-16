import csv
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation
from typing import TextIO


@dataclass(frozen=True, slots=True)
class SettlementRow:
    biller_reference: str
    amount: Decimal
    status: str


class SettlementCSVParser:
    REQUIRED_COLUMNS = {"biller_reference", "amount", "status"}

    def parse(self, source: TextIO) -> list[SettlementRow]:
        reader = csv.DictReader(source)
        if not reader.fieldnames or not self.REQUIRED_COLUMNS.issubset(
            {name.strip().lower() for name in reader.fieldnames}
        ):
            raise ValueError(
                "Settlement CSV requires columns: biller_reference, amount, status"
            )
        rows: list[SettlementRow] = []
        for line_number, raw in enumerate(reader, start=2):
            normalized = {
                (key or "").strip().lower(): (value or "").strip()
                for key, value in raw.items()
            }
            reference = normalized.get("biller_reference", "")
            status = normalized.get("status", "").upper()
            try:
                amount = Decimal(normalized.get("amount", ""))
            except (InvalidOperation, ValueError) as exc:
                raise ValueError(f"Invalid amount on CSV line {line_number}") from exc
            if not reference or not status or not amount.is_finite() or amount < 0:
                raise ValueError(f"Invalid settlement row on CSV line {line_number}")
            rows.append(
                SettlementRow(reference, amount.quantize(Decimal("0.01")), status)
            )
        return rows
