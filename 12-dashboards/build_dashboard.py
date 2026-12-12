#!/usr/bin/env python3
"""Сборка HTML-дашборда отдела продаж.

Скрипт не считает бизнес-метрики для отчёта: он только читает CSV,
проверяет данные и сериализует их в компактный JSON внутри HTML.
Все KPI, графики, таблица и выводы считаются в браузере.
"""

from __future__ import annotations

import argparse
import csv
import datetime as dt
import json
import sys
import tempfile
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent
DATA_PATH = ROOT / "data.csv"
TEMPLATE_PATH = ROOT / "src" / "dashboard_template.html"
OUT_PATH = ROOT / "dest" / "dashboards.html"

VENDOR_DIR = Path(tempfile.gettempdir()) / "opencode" / "hw-dashboards-vendor"

VENDOR_LIBS = [
    (
        "chart.umd.min.js",
        "https://cdn.jsdelivr.net/npm/chart.js@4.4.0/dist/chart.umd.min.js",
    ),
    (
        "datalabels.min.js",
        "https://cdn.jsdelivr.net/npm/chartjs-plugin-datalabels@2.2.0/dist/chartjs-plugin-datalabels.min.js",
    ),
    (
        "xlsx.full.min.js",
        "https://cdn.jsdelivr.net/npm/xlsx@0.18.5/dist/xlsx.full.min.js",
    ),
]

STATUSES = ["оплачен", "не оплачен", "отменён"]

REQUIRED_COLUMNS = [
    "order_id",
    "order_date",
    "status",
    "client_id",
    "client_name",
    "segment",
    "region",
    "industry",
    "client_registration_date",
    "manager_id",
    "manager_name",
    "sales_mode",
    "product",
    "product_category",
    "amount",
    "fact_amount",
    "quantity",
    "discount_pct",
    "time_spent_min",
    "plan_amount",
]

DATA_PLACEHOLDER = "/*__DASHBOARD_DATA__*/"
VENDOR_PLACEHOLDER = "<!--__VENDOR_SCRIPTS__-->"


class ValidationError(Exception):
    pass


def parse_date(value: str, row_number: int, column: str) -> dt.date:
    try:
        return dt.date.fromisoformat(value)
    except ValueError as exc:
        raise ValidationError(
            f"строка {row_number}: неверная дата в {column}: {value!r}"
        ) from exc


def as_int(value: str, row_number: int, column: str) -> int:
    try:
        number = float(value)
    except ValueError as exc:
        raise ValidationError(
            f"строка {row_number}: не число в {column}: {value!r}"
        ) from exc
    if number != int(number):
        raise ValidationError(
            f"строка {row_number}: ожидалось целое в {column}: {value!r}"
        )
    return int(number)


def load_rows(path: Path) -> tuple[list[str], list[dict[str, str]]]:
    if not path.exists():
        raise ValidationError(f"не найден файл данных: {path}")

    with path.open("r", encoding="utf-8-sig", newline="") as fh:
        reader = csv.DictReader(fh)
        columns = reader.fieldnames or []
        rows = list(reader)

    missing = [column for column in REQUIRED_COLUMNS if column not in columns]
    if missing:
        raise ValidationError(
            "в CSV нет обязательных колонок: " + ", ".join(missing)
        )
    if not rows:
        raise ValidationError("CSV пустой")

    return columns, rows


def validate_and_build(rows: list[dict[str, str]]) -> dict:
    seen_ids: set[str] = set()
    manager_names: dict[str, str] = {}
    order_status_counts = {status: 0 for status in STATUSES}
    plan_count = 0

    for index, row in enumerate(rows, start=2):
        order_id = row["order_id"].strip()
        if not order_id:
            raise ValidationError(f"строка {index}: пустой order_id")
        if order_id in seen_ids:
            raise ValidationError(f"строка {index}: дубль order_id {order_id}")
        seen_ids.add(order_id)

        status = row["status"].strip()
        if status not in STATUSES and status != "план":
            raise ValidationError(f"строка {index}: неизвестный статус {status!r}")

        order_date = parse_date(row["order_date"], index, "order_date")
        manager_id = row["manager_id"].strip()
        manager_name = row["manager_name"].strip()
        if not manager_id:
            raise ValidationError(f"строка {index}: пустой manager_id")
        if not manager_name:
            raise ValidationError(f"строка {index}: пустой manager_name")
        if manager_id in manager_names and manager_names[manager_id] != manager_name:
            raise ValidationError(
                f"строка {index}: у {manager_id} два разных имени: "
                f"{manager_names[manager_id]!r} и {manager_name!r}"
            )
        manager_names[manager_id] = manager_name

        amount = as_int(row["amount"], index, "amount")
        fact_amount = as_int(row["fact_amount"], index, "fact_amount")
        quantity = as_int(row["quantity"], index, "quantity")
        discount_pct = as_int(row["discount_pct"], index, "discount_pct")
        time_spent = as_int(row["time_spent_min"], index, "time_spent_min")
        plan_amount = as_int(row["plan_amount"], index, "plan_amount")

        if amount < 0 or fact_amount < 0 or plan_amount < 0:
            raise ValidationError(f"строка {index}: отрицательная сумма")
        if not 0 <= discount_pct <= 100:
            raise ValidationError(f"строка {index}: скидка вне 0–100%")

        if status == "план":
            plan_count += 1
            if plan_amount <= 0:
                raise ValidationError(
                    f"строка {index}: у плана должна быть plan_amount > 0"
                )
            if fact_amount != 0:
                raise ValidationError(f"строка {index}: у плана fact_amount != 0")
            if row["client_id"].strip():
                raise ValidationError(f"строка {index}: у плана заполнен client_id")
            if order_date.day != 1:
                raise ValidationError(
                    f"строка {index}: план должен быть на 1-е число месяца"
                )
            continue

        order_status_counts[status] += 1
        if not row["client_id"].strip():
            raise ValidationError(f"строка {index}: пустой client_id у заказа")
        if not row["segment"].strip():
            raise ValidationError(f"строка {index}: пустой segment у заказа")
        if not row["region"].strip():
            raise ValidationError(f"строка {index}: пустой region у заказа")
        if not row["industry"].strip():
            raise ValidationError(f"строка {index}: пустой industry у заказа")
        if quantity <= 0:
            raise ValidationError(f"строка {index}: quantity <= 0 у заказа")
        if time_spent < 0:
            raise ValidationError(f"строка {index}: time_spent_min < 0")
        if status == "оплачен":
            if fact_amount <= 0:
                raise ValidationError(
                    f"строка {index}: у оплаченного заказа fact_amount <= 0"
                )
            if fact_amount > amount:
                raise ValidationError(
                    f"строка {index}: fact_amount больше amount"
                )
        elif fact_amount != 0:
            raise ValidationError(
                f"строка {index}: у статуса {status!r} fact_amount != 0"
            )

        registration = row["client_registration_date"].strip()
        if registration:
            registration_date = parse_date(
                registration, index, "client_registration_date"
            )
            if registration_date > order_date:
                raise ValidationError(
                    f"строка {index}: клиент зарегистрирован позже заказа"
                )

    if plan_count == 0:
        raise ValidationError("в CSV нет строк плана")

    return {"manager_names": manager_names, "order_status_counts": order_status_counts}


def build_payload(rows: list[dict[str, str]], columns: list[str]) -> dict:
    orders_rows = [row for row in rows if row["status"] != "план"]
    plan_rows = [row for row in rows if row["status"] == "план"]

    managers = sorted(
        {
            (row["manager_id"].strip(), row["manager_name"].strip())
            for row in rows
        }
    )
    segments = sorted({row["segment"].strip() for row in orders_rows})
    regions = sorted({row["region"].strip() for row in orders_rows})
    industries = sorted({row["industry"].strip() for row in orders_rows})
    clients = sorted({row["client_id"].strip() for row in orders_rows})
    dates = sorted({row["order_date"] for row in orders_rows})

    manager_index = {manager_id: i for i, (manager_id, _) in enumerate(managers)}
    status_index = {status: i for i, status in enumerate(STATUSES)}
    segment_index = {value: i for i, value in enumerate(segments)}
    region_index = {value: i for i, value in enumerate(regions)}
    industry_index = {value: i for i, value in enumerate(industries)}
    client_index = {value: i for i, value in enumerate(clients)}
    date_index = {value: i for i, value in enumerate(dates)}

    def int_value(row: dict[str, str], column: str) -> int:
        return int(float(row[column]))

    orders = []
    for row in orders_rows:
        orders.append(
            [
                date_index[row["order_date"]],
                status_index[row["status"].strip()],
                manager_index[row["manager_id"].strip()],
                client_index[row["client_id"].strip()],
                segment_index[row["segment"].strip()],
                region_index[row["region"].strip()],
                industry_index[row["industry"].strip()],
                int_value(row, "amount"),
                int_value(row, "fact_amount"),
                int_value(row, "quantity"),
                int_value(row, "discount_pct"),
                int_value(row, "time_spent_min"),
            ]
        )

    plans = []
    for row in plan_rows:
        plans.append(
            [
                row["order_date"][:7],
                manager_index[row["manager_id"].strip()],
                int_value(row, "plan_amount"),
            ]
        )

    plans.sort(key=lambda item: (item[0], item[1]))

    # Проверяем, что план покрывает каждого менеджера в каждом месяце.
    plan_months = sorted({item[0] for item in plans})
    plan_pairs = {(item[1], item[0]) for item in plans}
    missing_plans = [
        f"{managers[manager_idx][0]} / {month}"
        for month in plan_months
        for manager_idx in range(len(managers))
        if (manager_idx, month) not in plan_pairs
    ]
    if missing_plans:
        raise ValidationError(
            "в планах есть пропуски: " + ", ".join(missing_plans[:12])
        )

    data_min = dates[0]
    data_max = dates[-1]

    payload = {
        "meta": {
            "dataMin": data_min,
            "dataMax": data_max,
            "builtAt": dt.datetime.now().astimezone().isoformat(timespec="seconds"),
            "source": "data.csv",
            "orderCount": len(orders),
            "planCount": len(plans),
            "clientCount": len(clients),
            "managerCount": len(managers),
            "columns": len(columns),
        },
        "dims": {
            "managers": [[manager_id, name] for manager_id, name in managers],
            "statuses": STATUSES,
            "segments": segments,
            "regions": regions,
            "industries": industries,
        },
        "dates": dates,
        "clients": clients,
        "orders": orders,
        "plans": plans,
    }

    # Проверка, что план покрывает весь период данных по месяцам.
    expected_months = []
    year, month = map(int, data_min[:7].split("-"))
    last_year, last_month = map(int, data_max[:7].split("-"))
    while (year, month) <= (last_year, last_month):
        expected_months.append(f"{year:04d}-{month:02d}")
        month += 1
        if month == 13:
            month = 1
            year += 1

    missing_months = [month for month in expected_months if month not in plan_months]
    if missing_months:
        raise ValidationError(
            "в планах нет месяцев: " + ", ".join(missing_months)
        )

    return payload


def audit(rows: list[dict[str, str]]) -> None:
    orders = [row for row in rows if row["status"] != "план"]
    plans = [row for row in rows if row["status"] == "план"]

    dates = sorted(row["order_date"] for row in orders)
    data_min, data_max = dates[0], dates[-1]

    ytd = [
        row
        for row in orders
        if row["order_date"][:4] == "2026" and int(row["order_date"][5:7]) <= 10
    ]
    paid = [row for row in ytd if row["status"] == "оплачен"]
    revenue = sum(float(row["fact_amount"]) for row in paid)
    plan = sum(
        float(row["plan_amount"])
        for row in plans
        if row["order_date"][:4] == "2026" and int(row["order_date"][5:7]) <= 10
    )
    clients = {row["client_id"] for row in ytd}

    def fmt(value: float) -> str:
        return f"{value:,.0f}".replace(",", " ")

    print("Проверка data.csv")
    print(f"  строк: {len(rows)} (заказов {len(orders)}, планов {len(plans)})")
    print(f"  период: {data_min} — {data_max}")
    print(
        f"  менеджеров: {len({row['manager_id'] for row in rows})}, "
        f"клиентов: {len({row['client_id'] for row in orders})}"
    )
    print()
    print("Контрольный срез 2026, январь–октябрь:")
    print(f"  выручка:      {fmt(revenue)} ₽")
    print(f"  план:         {fmt(plan)} ₽")
    print(f"  выполнение:   {revenue / plan * 100:.1f}%")
    print(f"  заказы:       {fmt(len(ytd))}")
    print(f"  оплачено:     {fmt(len(paid))}")
    print(f"  клиенты:      {fmt(len(clients))}")
    print(f"  средний чек:  {fmt(revenue / len(paid))} ₽")


def fetch_vendor(name: str, url: str) -> str:
    VENDOR_DIR.mkdir(parents=True, exist_ok=True)
    target = VENDOR_DIR / name
    if target.exists() and target.stat().st_size > 0:
        return target.read_text(encoding="utf-8")

    request = urllib.request.Request(
        url, headers={"User-Agent": "hw-dashboards/1.0 (+local build)"}
    )
    with urllib.request.urlopen(request, timeout=60) as response:
        content = response.read().decode("utf-8")
    target.write_text(content, encoding="utf-8")
    return content


def vendor_scripts(use_cdn: bool) -> str:
    if use_cdn:
        return "\n".join(
            f'<script src="{url}" crossorigin="anonymous"></script>'
            for _, url in VENDOR_LIBS
        )

    blocks = []
    for name, url in VENDOR_LIBS:
        try:
            content = fetch_vendor(name, url)
        except Exception as exc:  # noqa: BLE001 - собираем понятный fallback
            print(
                f"Не удалось скачать {name}: {exc}. Использую CDN для этой библиотеки.",
                file=sys.stderr,
            )
            blocks.append(f'<script src="{url}" crossorigin="anonymous"></script>')
            continue
        blocks.append(f"<script>/* {name} */\n{content}\n</script>")
    return "\n".join(blocks)


def render(payload: dict, use_cdn: bool) -> None:
    if not TEMPLATE_PATH.exists():
        raise ValidationError(f"не найден шаблон: {TEMPLATE_PATH}")

    template = TEMPLATE_PATH.read_text(encoding="utf-8")
    for placeholder, label in (
        (DATA_PLACEHOLDER, "данных"),
        (VENDOR_PLACEHOLDER, "библиотек"),
    ):
        if placeholder not in template:
            raise ValidationError(
                f"в шаблоне нет плейсхолдера {placeholder} ({label})"
            )

    raw_json = json.dumps(payload, ensure_ascii=False, separators=(",", ":"))
    # Безопасно для вставки внутрь <script type="application/json">.
    raw_json = raw_json.replace("<", "\\u003c")

    html = template.replace(DATA_PLACEHOLDER, raw_json, 1)
    html = html.replace(VENDOR_PLACEHOLDER, vendor_scripts(use_cdn), 1)

    OUT_PATH.parent.mkdir(parents=True, exist_ok=True)
    OUT_PATH.write_text(html, encoding="utf-8")

    size_mb = OUT_PATH.stat().st_size / (1024 * 1024)
    meta = payload["meta"]
    print("OK: дашборд собран")
    print(
        f"  заказов: {meta['orderCount']}, планов: {meta['planCount']}, "
        f"клиентов: {meta['clientCount']}"
    )
    print(f"  период: {meta['dataMin']} — {meta['dataMax']}")
    print(
        f"  файл: {OUT_PATH} ({size_mb:.2f} MB), "
        f"библиотеки: {'CDN' if use_cdn else 'встроены'}"
    )


def main() -> int:
    parser = argparse.ArgumentParser(description="Сборка HTML-дашборда отдела продаж")
    parser.add_argument(
        "--check",
        action="store_true",
        help="только проверить данные и вывести контрольные суммы",
    )
    parser.add_argument(
        "--cdn",
        action="store_true",
        help="не встраивать библиотеки, подключить их с CDN",
    )
    args = parser.parse_args()

    try:
        columns, rows = load_rows(DATA_PATH)
        validate_and_build(rows)
        if args.check:
            audit(rows)
            return 0
        payload = build_payload(rows, columns)
        audit(rows)
        render(payload, use_cdn=args.cdn)
        return 0
    except ValidationError as exc:
        print(f"Ошибка данных: {exc}", file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        return 130


if __name__ == "__main__":
    raise SystemExit(main())
