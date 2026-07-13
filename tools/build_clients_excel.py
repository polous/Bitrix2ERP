import argparse
import json
import sys
from collections import Counter
from datetime import datetime
from pathlib import Path

from openpyxl import Workbook
from openpyxl.styles import Alignment, Font, PatternFill
from openpyxl.utils import get_column_letter


ROOT = Path(__file__).resolve().parents[1]
DEFAULT_INPUT = ROOT / "clients.enriched.json"
DEFAULT_OUTPUT = ROOT / "outputs" / "clients_okved_1c" / "clients_1c_okved.xlsx"

try:
    sys.stdout.reconfigure(encoding="utf-8")
    sys.stderr.reconfigure(encoding="utf-8")
except Exception:
    pass

CLIENT_COLUMNS = [
    ("Новизна", "_newness"),
    ("Клиент", "name"),
    ("ИНН", "inn"),
    ("ОГРН/ОГРНИП", "ogrn"),
    ("ОКВЭД", "okved"),
    ("Название ОКВЭД", "okvedName"),
    ("Тип активности", "activityType"),
    ("Регион", "region"),
    ("Адрес", "address"),
    ("Контур", "businessContour"),
    ("Контур: выручка / заказы", "businessContourStats"),
    ("Менеджер", "manager"),
    ("Дата последнего заказа", "lastOrderDate"),
    ("Товары", "products"),
    ("Выручка", "revenue"),
    ("Килограммы", "kg"),
    ("Потенциал", "potential"),
    ("Телефон", "phone"),
    ("Email", "email"),
]

WIDTHS = {
    "Клиент": 36,
    "ИНН": 14,
    "ОГРН/ОГРНИП": 16,
    "ОКВЭД": 12,
    "Название ОКВЭД": 38,
    "Тип активности": 20,
    "Регион": 24,
    "Адрес": 44,
    "Контур": 20,
    "Контур: выручка / заказы": 28,
    "Менеджер": 22,
    "Дата последнего заказа": 20,
    "Товары": 52,
    "Выручка": 15,
    "Килограммы": 14,
    "Потенциал": 12,
    "Телефон": 22,
    "Email": 30,
    "Новизна": 14,
}


def load_payload(path):
    payload = json.loads(Path(path).read_text(encoding="utf-8-sig"))
    if not isinstance(payload, dict) or not isinstance(payload.get("clients"), list):
        raise ValueError(f"{path} must be a JSON object with a clients array")
    return payload


def products_text(value):
    if isinstance(value, list):
        return " | ".join(str(item).strip() for item in value if str(item).strip())
    return str(value or "").strip()


def contours_text(client):
    value = client.get("businessContours")
    if isinstance(value, list):
        return ", ".join(str(item).strip() for item in value if str(item).strip())
    return str(client.get("businessContour") or "").strip()


def contour_stats_text(value):
    if not isinstance(value, list):
        return ""
    parts = []
    for item in value:
        if not isinstance(item, dict):
            continue
        contour = str(item.get("contour") or "").strip()
        if not contour:
            continue
        revenue = float(item.get("revenue") or 0)
        order_count = int(item.get("orderCount") or 0)
        parts.append(f"{contour}: {revenue:,.2f}; заказов: {order_count}".replace(",", " "))
    return " | ".join(parts)


def parse_date(value):
    if not value:
        return None
    text = str(value)
    try:
        return datetime.fromisoformat(text)
    except ValueError:
        return text


def client_row(client):
    row = []
    for _, field in CLIENT_COLUMNS:
        if field == "_newness":
            value = "Новый" if client.get("isNewInLastUpdate") else ""
        elif field == "businessContour":
            value = contours_text(client)
        elif field == "businessContourStats":
            value = contour_stats_text(client.get("businessContourStats"))
        else:
            value = client.get(field)
        if field in {"inn", "ogrn", "okved"}:
            value = str(value or "").strip()
        elif field == "products":
            value = products_text(value)
        elif field == "lastOrderDate":
            value = parse_date(value)
        row.append(value if value is not None else "")
    return row


def add_summary(workbook, payload, clients):
    sheet = workbook.create_sheet("Сводка")
    with_okved = sum(1 for client in clients if str(client.get("okved") or "").strip())
    total_revenue = sum(float(client.get("revenue") or 0) for client in clients)
    total_kg = sum(float(client.get("kg") or 0) for client in clients)
    by_activity = Counter(client.get("activityType") or "Не определен" for client in clients)
    by_potential = Counter(client.get("potential") or "Не указан" for client in clients)
    by_contour = Counter(contours_text(client) or "Не определен" for client in clients)

    rows = [
        ("Показатель", "Значение"),
        ("Клиентов всего", len(clients)),
        ("Клиентов с ОКВЭД", with_okved),
        ("Клиентов без ОКВЭД", len(clients) - with_okved),
        ("Выручка", total_revenue),
        ("Килограммы", total_kg),
        ("Период начала", payload.get("periodStart") or ""),
        ("Период конца", payload.get("periodEnd") or ""),
        ("Сформировано", datetime.now().strftime("%Y-%m-%d %H:%M:%S")),
        ("", ""),
        ("Тип активности", "Клиентов"),
    ]
    rows.extend(by_activity.most_common())
    rows.extend([("", ""), ("Контур", "Клиентов")])
    rows.extend(by_contour.most_common())
    rows.extend([("", ""), ("Потенциал", "Клиентов")])
    rows.extend(by_potential.most_common())

    for row in rows:
        sheet.append(row)

    style_summary(sheet)


def add_clients(workbook, clients):
    sheet = workbook.create_sheet("Клиенты", 0)
    sheet.append([title for title, _ in CLIENT_COLUMNS])
    for client in clients:
        sheet.append(client_row(client))
    style_clients(sheet)


def style_header(row):
    fill = PatternFill("solid", fgColor="1F4E78")
    font = Font(color="FFFFFF", bold=True)
    for cell in row:
        cell.fill = fill
        cell.font = font
        cell.alignment = Alignment(wrap_text=True, vertical="center")


def style_clients(sheet):
    style_header(sheet[1])
    new_fill = PatternFill("solid", fgColor="FFF2CC")
    new_font = Font(color="9C5700", bold=True)
    sheet.freeze_panes = "A2"
    sheet.auto_filter.ref = sheet.dimensions
    for index, (title, field) in enumerate(CLIENT_COLUMNS, start=1):
        letter = get_column_letter(index)
        sheet.column_dimensions[letter].width = WIDTHS.get(title, 18)
        for cell in sheet[letter]:
            cell.alignment = Alignment(wrap_text=True, vertical="top")
        if field in {"inn", "ogrn", "okved"}:
            for cell in sheet[letter]:
                cell.number_format = "@"
        if field == "lastOrderDate":
            for cell in sheet[letter][1:]:
                cell.number_format = "yyyy-mm-dd hh:mm"
        if field == "revenue":
            for cell in sheet[letter][1:]:
                cell.number_format = '#,##0.00'
        if field == "kg":
            for cell in sheet[letter][1:]:
                cell.number_format = '#,##0.00'
    for row in sheet.iter_rows(min_row=2, max_row=sheet.max_row):
        if row[0].value == "Новый":
            for cell in row:
                cell.fill = new_fill
            row[0].font = new_font
    sheet.row_dimensions[1].height = 28


def style_summary(sheet):
    style_header(sheet[1])
    sheet.freeze_panes = "A2"
    sheet.column_dimensions["A"].width = 30
    sheet.column_dimensions["B"].width = 22
    for row in sheet.iter_rows():
        for cell in row:
            cell.alignment = Alignment(wrap_text=True, vertical="top")
    for cell in sheet["B"]:
        if isinstance(cell.value, (int, float)):
            cell.number_format = "#,##0.00" if isinstance(cell.value, float) else "#,##0"


def main():
    parser = argparse.ArgumentParser(description="Build compact Excel workbook from enriched clients JSON.")
    parser.add_argument("--input", default=str(DEFAULT_INPUT))
    parser.add_argument("--output", default=str(DEFAULT_OUTPUT))
    args = parser.parse_args()

    payload = load_payload(args.input)
    clients = payload["clients"]

    workbook = Workbook()
    workbook.remove(workbook.active)
    add_clients(workbook, clients)
    add_summary(workbook, payload, clients)

    output_path = Path(args.output)
    output_path.parent.mkdir(parents=True, exist_ok=True)
    workbook.save(output_path)
    print(json.dumps({
        "input": str(Path(args.input).resolve()),
        "output": str(output_path.resolve()),
        "clients": len(clients),
        "withOkved": sum(1 for client in clients if str(client.get("okved") or "").strip()),
        "sheets": workbook.sheetnames,
    }, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
