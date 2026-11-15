import argparse
import csv
from dataclasses import dataclass
from datetime import date, datetime
from decimal import Decimal, ROUND_HALF_UP
from pathlib import Path
from typing import Optional

ZERO = Decimal("0.00")


def parse_date(value: str) -> Optional[date]:
    cleaned = value.strip()
    if not cleaned:
        return None
    for fmt in ("%Y-%m-%d", "%d.%m.%Y"):
        try:
            return datetime.strptime(cleaned, fmt).date()
        except ValueError:
            continue
    raise ValueError(f"Некорректный формат даты: {value!r}")


def parse_money(value: str) -> Decimal:
    return Decimal(value.strip()).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)


def fmt_money(value: Decimal) -> str:
    return f"{value:,.2f}".replace(",", " ")


@dataclass(frozen=True)
class Contract:
    contract_id: str
    contractor: str
    amount: Decimal
    signed_at: date


@dataclass(frozen=True)
class Work:
    work_id: str
    contract_id: str
    title: str
    price: Decimal
    raw_status: str
    completed_at: Optional[date]
    cancelled_at: Optional[date]

    def status_as_of(self, report_date: date) -> str:
        if self.cancelled_at and self.cancelled_at <= report_date:
            return "cancelled"
        if self.completed_at and self.completed_at <= report_date:
            return "done"
        return "planned"


@dataclass(frozen=True)
class Payment:
    payment_id: str
    contract_id: str
    work_id: Optional[str]
    purpose: str
    amount: Decimal
    raw_status: str
    created_at: date
    paid_at: Optional[date]
    refunded_at: Optional[date]

    def status_as_of(self, report_date: date) -> str:
        if self.created_at > report_date:
            return "future"
        if self.refunded_at and self.refunded_at <= report_date:
            return "refunded"
        if self.paid_at and self.paid_at <= report_date:
            return "paid"
        if self.raw_status == "queued":
            return "queued"
        return "unpaid"


@dataclass
class WorkReportRow:
    work_id: str
    contract_id: str
    title: str
    status: str
    price: Decimal
    payable: Decimal
    direct_paid: Decimal
    advance_allocated: Decimal
    total_paid: Decimal
    remaining: Decimal


@dataclass
class ContractReport:
    contract: Contract
    works: list[WorkReportRow]
    active_works_total: Decimal
    cancelled_works_total: Decimal
    total_paid: Decimal
    total_remaining: Decimal
    unallocated_advance: Decimal
    queued_total: Decimal


def load_data(data: Path) -> tuple[list[Contract], list[Work], list[Payment]]:
    with open(data / "contracts.csv", encoding="utf-8-sig", newline="") as f:
        contracts = [
            Contract(
                contract_id=row["contract_id"].strip(),
                contractor=row["contractor"].strip(),
                amount=parse_money(row["amount"]),
                signed_at=parse_date(row["signed_at"]),
            )
            for row in csv.DictReader(f)
        ]

    with open(data / "works.csv", encoding="utf-8-sig", newline="") as f:
        works = [
            Work(
                work_id=row["work_id"].strip(),
                contract_id=row["contract_id"].strip(),
                title=row["title"].strip(),
                price=parse_money(row["price"]),
                raw_status=row["status"].strip(),
                completed_at=parse_date(row["completed_at"]),
                cancelled_at=parse_date(row["cancelled_at"]),
            )
            for row in csv.DictReader(f)
        ]

    with open(data / "payments.csv", encoding="utf-8-sig", newline="") as f:
        payments = [
            Payment(
                payment_id=row["payment_id"].strip(),
                contract_id=row["contract_id"].strip(),
                work_id=row["work_id"].strip() or None,
                purpose=row["purpose"].strip(),
                amount=parse_money(row["amount"]),
                raw_status=row["status"].strip(),
                created_at=parse_date(row["created_at"]),
                paid_at=parse_date(row["paid_at"]),
                refunded_at=parse_date(row["refunded_at"]),
            )
            for row in csv.DictReader(f)
        ]

    return contracts, works, payments


def build_report(
    contracts: list[Contract],
    works: list[Work],
    payments: list[Payment],
    report_date: date,
) -> list[ContractReport]:
    reports: list[ContractReport] = []

    for contract in contracts:
        c_works = [w for w in works if w.contract_id == contract.contract_id]
        c_payments = [p for p in payments if p.contract_id == contract.contract_id]

        direct_paid: dict[str, Decimal] = {w.work_id: ZERO for w in c_works}
        unallocated_pool = ZERO
        queued_total = ZERO

        for p in c_payments:
            st = p.status_as_of(report_date)
            if st == "paid":
                if p.work_id and p.work_id in direct_paid:
                    direct_paid[p.work_id] += p.amount
                else:
                    unallocated_pool += p.amount
            elif st == "queued":
                queued_total += p.amount

        done_works = sorted(
            [w for w in c_works if w.status_as_of(report_date) == "done"],
            key=lambda w: (w.completed_at or date.max, w.work_id),
        )
        planned_works = sorted(
            [w for w in c_works if w.status_as_of(report_date) == "planned"],
            key=lambda w: w.work_id,
        )

        advance_allocated: dict[str, Decimal] = {w.work_id: ZERO for w in c_works}
        pool_left = unallocated_pool

        for w in done_works + planned_works:
            need = max(ZERO, w.price - direct_paid[w.work_id])
            take = min(pool_left, need)
            advance_allocated[w.work_id] = take
            pool_left -= take

        work_rows: list[WorkReportRow] = []
        active_total = ZERO
        cancelled_total = ZERO
        paid_total = ZERO
        remaining_total = ZERO

        for w in c_works:
            st = w.status_as_of(report_date)
            payable = ZERO if st == "cancelled" else w.price
            w_direct = direct_paid[w.work_id]
            w_advance = advance_allocated[w.work_id]
            w_paid = w_direct + w_advance
            w_rem = payable - w_paid

            if st == "cancelled":
                cancelled_total += w.price
            else:
                active_total += w.price

            paid_total += w_paid
            remaining_total += w_rem

            work_rows.append(
                WorkReportRow(
                    work_id=w.work_id,
                    contract_id=w.contract_id,
                    title=w.title,
                    status=st,
                    price=w.price,
                    payable=payable,
                    direct_paid=w_direct,
                    advance_allocated=w_advance,
                    total_paid=w_paid,
                    remaining=w_rem,
                )
            )

        reports.append(
            ContractReport(
                contract=contract,
                works=work_rows,
                active_works_total=active_total,
                cancelled_works_total=cancelled_total,
                total_paid=paid_total + pool_left,
                total_remaining=remaining_total,
                unallocated_advance=pool_left,
                queued_total=queued_total,
            )
        )

    return reports


def print_console_report(reports: list[ContractReport], report_date: date) -> None:
    print(f"ОТЧЁТ ПО ОПЛАТАМ ДОГОВОРОВ И РАБОТ НА {report_date.strftime('%d.%m.%Y')}")
    print("=" * 102)

    for rep in reports:
        c = rep.contract
        print(
            f"\nДоговор {c.contract_id} | Подрядчик: {c.contractor} | "
            f"Сумма договора: {fmt_money(c.amount)} ₽"
        )
        print("-" * 102)
        header = (
            f"{'ID':<6} {'Работа':<30} {'Статус':<10} "
            f"{'Цена, ₽':>12} {'Выплачено, ₽':>14} {'Осталось, ₽':>14}"
        )
        print(header)
        print("-" * 102)

        for row in rep.works:
            price_str = fmt_money(row.price)
            print(
                f"{row.work_id:<6} {row.title:<30} {row.status:<10} "
                f"{price_str:>12} {fmt_money(row.total_paid):>14} {fmt_money(row.remaining):>14}"
            )

        print("-" * 102)
        print(
            f"ИТОГО по договору {c.contract_id}: "
            f"активных работ на {fmt_money(rep.active_works_total)} ₽ | "
            f"выплачено {fmt_money(rep.total_paid)} ₽ | "
            f"осталось оплатить {fmt_money(rep.total_remaining)} ₽"
        )
        if rep.cancelled_works_total > ZERO:
            print(
                f"  * Отменено работ на {fmt_money(rep.cancelled_works_total)} ₽ "
                f"(разница с суммой договора {fmt_money(c.amount)} ₽)"
            )
        if rep.queued_total > ZERO:
            print(f"  * Платежи в очереди (не списаны): {fmt_money(rep.queued_total)} ₽")
        if rep.unallocated_advance > ZERO:
            print(f"  * Свободный остаток аванса сверх всех работ: {fmt_money(rep.unallocated_advance)} ₽")


def export_csv(reports: list[ContractReport], output_path: Path) -> None:
    with open(output_path, "w", encoding="utf-8-sig", newline="") as f:
        writer = csv.writer(f, delimiter=";")
        writer.writerow(
            [
                "contract_id",
                "contractor",
                "work_id",
                "title",
                "status_on_date",
                "price",
                "direct_paid",
                "advance_allocated",
                "total_paid",
                "remaining",
            ]
        )
        for rep in reports:
            for row in rep.works:
                writer.writerow(
                    [
                        rep.contract.contract_id,
                        rep.contract.contractor,
                        row.work_id,
                        row.title,
                        row.status,
                        f"{row.price:.2f}",
                        f"{row.direct_paid:.2f}",
                        f"{row.advance_allocated:.2f}",
                        f"{row.total_paid:.2f}",
                        f"{row.remaining:.2f}",
                    ]
                )


def main() -> None:
    parser = argparse.ArgumentParser(description="Отчёт по взаиморасчётам по договорам и работам.")
    parser.add_argument("--date", default="10.11.2026", help="Дата отчёта (ДД.ММ.ГГГГ или ГГГГ-ММ-ДД)")
    parser.add_argument("--data", default="data", help="Путь к папке с CSV-файлами")
    parser.add_argument("--csv-out", default=None, help="Необязательный путь для выгрузки CSV")
    args = parser.parse_args()

    report_date = parse_date(args.date)
    contracts, works, payments = load_data(Path(args.data))
    reports = build_report(contracts, works, payments, report_date)

    print_console_report(reports, report_date)
    if args.csv_out:
        export_csv(reports, Path(args.csv_out))
        print(f"\nCSV-отчёт сохранён в: {args.csv_out}")


if __name__ == "__main__":
    main()