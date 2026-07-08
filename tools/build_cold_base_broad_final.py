import json
import re
from collections import Counter
from pathlib import Path

from openpyxl import Workbook, load_workbook
from openpyxl.styles import Alignment, Font, PatternFill
from openpyxl.utils import get_column_letter


ROOT = Path(__file__).resolve().parents[1]
PIPELINE = ROOT / "work" / "cold_pipeline"
SOURCE_XLSX = ROOT / "Объединенная база АПРЕЛЬ 2026.xlsx"
ERP_JSON = ROOT / "clients.enriched.json"
STAGE2_XLSX = PIPELINE / "cold_base_stage2_identifiers.xlsx"
ENRICHED_JSON = PIPELINE / "cold_clients_enriched_identified_offline.json"
OUTPUT_XLSX = PIPELINE / "cold_base_final_broad_leads.xlsx"
REPORT_JSON = PIPELINE / "cold_base_final_broad_report.json"

MANAGER_HEADERS = [
    "№",
    "Название компании",
    "ИНН",
    "Тип компании",
    "Город",
    "Регион / Область",
    "Адрес",
    "Телефон",
    "Email",
    "Сайт",
    "Контактное лицо",
    "Менеджер",
    "Продают азиатские продукты",
    "Продают пельмени/гёдза/дамплинги",
    "Вероятность интереса к дамплингам",
    "Статус",
    "Дата звонка",
    "Дата следующего звонка",
    "Комментарий",
    "Источник",
]

OUTPUT_HEADERS = [
    "Название компании",
    "ИНН",
    "ОГРН",
    "ОКВЭД",
    "Расшифровка ОКВЭД",
    "Статус ОКВЭД",
    "Тип деятельности",
    "Тип компании",
    "Город",
    "Регион / Область",
    "Адрес",
    "Телефон",
    "Email",
    "Сайт",
    "Контактное лицо",
    "Менеджер",
    "Статус",
    "Дата звонка",
    "Дата следующего звонка",
    "Комментарий",
    "Источник",
]

LEGAL_WORDS = {
    "общество",
    "ограниченной",
    "ответственностью",
    "ооо",
    "оао",
    "пао",
    "ао",
    "зао",
    "ип",
    "индивидуальный",
    "предприниматель",
    "тд",
    "тк",
    "гк",
    "группа",
    "компаний",
    "компания",
    "фирма",
}


def norm_digits(value):
    if value is None:
        return ""
    if isinstance(value, float) and value.is_integer():
        return str(int(value))
    if isinstance(value, int):
        return str(value)
    return re.sub(r"\D+", "", str(value))


def valid_inn(value):
    digits = norm_digits(value)
    return digits if len(digits) in {10, 12} else ""


def normalize_name(value):
    text = str(value or "").lower().replace("ё", "е")
    text = re.sub(r"[\"«»“”„']", " ", text)
    text = re.sub(r"[^a-zа-я0-9]+", " ", text)
    tokens = [token for token in text.split() if token not in LEGAL_WORDS and len(token) > 1]
    return " ".join(tokens)


def name_keys(value):
    result = set()
    for part in str(value or "").split("|"):
        normalized = normalize_name(part)
        if len(normalized) >= 3:
            result.add(normalized)
    normalized = normalize_name(value)
    if len(normalized) >= 3:
        result.add(normalized)
    return result


def number_keys(value):
    result = set()
    for part in str(value or "").split("|"):
        digits = norm_digits(part)
        if digits:
            result.add(digits)
    return result


def load_erp_okveds():
    clients = json.loads(ERP_JSON.read_text(encoding="utf-8-sig")).get("clients", [])
    return {str(client.get("okved") or "").strip() for client in clients if str(client.get("okved") or "").strip()}


def read_sheet(path, sheet_index=0):
    workbook = load_workbook(path, data_only=True)
    sheet = workbook.worksheets[sheet_index]
    headers = [cell.value if cell.value else f"col_{index + 1}" for index, cell in enumerate(sheet[1])]
    rows = []
    for values in sheet.iter_rows(min_row=2, values_only=True):
        if not any(value is not None and str(value).strip() for value in values):
            continue
        rows.append({headers[index]: values[index] if index < len(values) else None for index in range(len(headers))})
    return headers, rows


def load_enrichment():
    payload = json.loads(ENRICHED_JSON.read_text(encoding="utf-8-sig"))
    by_row = {}
    for client in payload.get("clients", []):
        source_row = str(client.get("externalId") or "").replace("cold:", "")
        by_row[source_row] = client
    return by_row


def as_text(value):
    if value is None:
        return ""
    if isinstance(value, float) and value.is_integer():
        return str(int(value))
    return str(value).strip()


def compact_row(row, enriched):
    final_inn = enriched.get("inn") or row.get("_foundInn") or row.get("ИНН") or ""
    final_ogrn = enriched.get("ogrn") or row.get("_foundOgrn") or ""
    return {
        "Название компании": as_text(row.get("Название компании")),
        "ИНН": as_text(final_inn),
        "ОГРН": as_text(final_ogrn),
        "ОКВЭД": as_text(enriched.get("okved")),
        "Расшифровка ОКВЭД": as_text(enriched.get("okvedName")),
        "Статус ОКВЭД": as_text(enriched.get("okvedStatus")),
        "Тип деятельности": as_text(enriched.get("activityType")),
        "Тип компании": as_text(row.get("Тип компании")),
        "Город": as_text(row.get("Город")),
        "Регион / Область": as_text(row.get("Регион / Область")),
        "Адрес": as_text(row.get("Адрес")),
        "Телефон": as_text(row.get("Телефон")),
        "Email": as_text(row.get("Email")),
        "Сайт": as_text(row.get("Сайт")),
        "Контактное лицо": as_text(row.get("Контактное лицо")),
        "Менеджер": as_text(row.get("Менеджер")),
        "Статус": as_text(row.get("Статус")),
        "Дата звонка": as_text(row.get("Дата звонка")),
        "Дата следующего звонка": as_text(row.get("Дата следующего звонка")),
        "Комментарий": as_text(row.get("Комментарий")),
        "Источник": as_text(row.get("Источник")),
    }


def build_final_rows():
    erp_okveds = load_erp_okveds()
    _, stage_rows = read_sheet(STAGE2_XLSX)
    enriched_by_row = load_enrichment()

    final_rows = []
    excluded_wrong_okved = []
    for row in stage_rows:
        source_row = str(row.get("_sourceRow") or "")
        enriched = enriched_by_row.get(source_row, {})
        okved = str(enriched.get("okved") or "").strip()
        if okved and okved not in erp_okveds:
            excluded_wrong_okved.append(compact_row(row, enriched))
            continue
        out = compact_row(row, enriched)
        out["_sourceRow"] = source_row
        out["_sourceRows"] = str(row.get("_duplicateRows") or source_row)
        out["_numbers"] = str(row.get("№") or "")
        final_rows.append(out)
    return final_rows, excluded_wrong_okved


def make_indexes(rows):
    by_inn = {}
    by_name = {}
    by_number = {}
    by_source_row = {}
    for row in rows:
        row_id = row["_sourceRow"]
        by_source_row[row_id] = row
        for source_row in number_keys(row.get("_sourceRows")):
            by_source_row[source_row] = row
        inn = valid_inn(row.get("ИНН"))
        if inn:
            by_inn.setdefault(inn, row)
        for key in name_keys(row.get("Название компании")):
            by_name.setdefault(key, row)
        for key in number_keys(row.get("_numbers")):
            by_number.setdefault(key, row)
    return by_inn, by_name, by_number, by_source_row


def row_from_manager_values(values, has_header):
    headers = MANAGER_HEADERS if not has_header else [header for header in MANAGER_HEADERS]
    return {headers[index]: values[index] if index < len(values) else None for index in range(len(headers))}


def match_manager_row(row, indexes):
    by_inn, by_name, by_number, _ = indexes
    inn = valid_inn(row.get("ИНН"))
    if inn and inn in by_inn:
        return by_inn[inn]
    for key in name_keys(row.get("Название компании")):
        if key in by_name:
            return by_name[key]
    for key in number_keys(row.get("№")):
        if key in by_number:
            return by_number[key]
    return None


def load_manager_sheets(indexes):
    workbook = load_workbook(SOURCE_XLSX, data_only=True)
    result = {}
    for sheet in workbook.worksheets[1:]:
        rows = []
        seen = set()
        first_values = next(sheet.iter_rows(min_row=1, max_row=1, values_only=True), ())
        has_header = bool(first_values and first_values[0] == "№")
        start_row = 2 if has_header else 1
        for values in sheet.iter_rows(min_row=start_row, values_only=True):
            if not any(value is not None and str(value).strip() for value in values):
                continue
            source_row = row_from_manager_values(values, has_header)
            matched = match_manager_row(source_row, indexes)
            if not matched:
                continue
            key = matched["_sourceRow"]
            if key in seen:
                continue
            seen.add(key)
            clean = {header: matched.get(header, "") for header in OUTPUT_HEADERS}
            if source_row.get("Менеджер"):
                clean["Менеджер"] = as_text(source_row.get("Менеджер"))
            rows.append(clean)
        result[sheet.title] = rows
    return result


def clean_output_rows(rows):
    return [{header: row.get(header, "") for header in OUTPUT_HEADERS} for row in rows]


def write_workbook(path, sheets):
    workbook = Workbook()
    workbook.remove(workbook.active)
    header_fill = PatternFill("solid", fgColor="1F4E78")
    header_font = Font(color="FFFFFF", bold=True)
    thin_fill = PatternFill("solid", fgColor="D9EAF7")
    widths = {
        "Название компании": 36,
        "ИНН": 14,
        "ОГРН": 16,
        "ОКВЭД": 12,
        "Расшифровка ОКВЭД": 36,
        "Статус ОКВЭД": 18,
        "Тип деятельности": 18,
        "Тип компании": 28,
        "Город": 22,
        "Регион / Область": 20,
        "Адрес": 36,
        "Телефон": 26,
        "Email": 28,
        "Сайт": 22,
        "Контактное лицо": 24,
        "Менеджер": 18,
        "Статус": 22,
        "Дата звонка": 16,
        "Дата следующего звонка": 20,
        "Комментарий": 42,
        "Источник": 24,
    }
    for title, rows in sheets:
        sheet = workbook.create_sheet(title[:31])
        sheet.append(OUTPUT_HEADERS)
        for row in rows:
            sheet.append([row.get(header, "") for header in OUTPUT_HEADERS])
        for cell in sheet[1]:
            cell.fill = header_fill
            cell.font = header_font
            cell.alignment = Alignment(wrap_text=True, vertical="center")
        sheet.freeze_panes = "A2"
        sheet.auto_filter.ref = sheet.dimensions
        for index, header in enumerate(OUTPUT_HEADERS, start=1):
            letter = get_column_letter(index)
            sheet.column_dimensions[letter].width = widths.get(header, 18)
            for cell in sheet[letter]:
                cell.alignment = Alignment(wrap_text=True, vertical="top")
            if header in {"ИНН", "ОГРН", "ОКВЭД"}:
                for cell in sheet[letter]:
                    cell.number_format = "@"
        for row_index in range(2, sheet.max_row + 1):
            if row_index % 2 == 0:
                for cell in sheet[row_index]:
                    cell.fill = thin_fill
    path.parent.mkdir(parents=True, exist_ok=True)
    workbook.save(path)


def main():
    final_rows_with_meta, excluded_wrong_okved = build_final_rows()
    indexes = make_indexes(final_rows_with_meta)
    manager_sheets = load_manager_sheets(indexes)

    main_rows = clean_output_rows(final_rows_with_meta)
    sheets = [("Все лиды", main_rows)]
    for title, rows in manager_sheets.items():
        sheets.append((title, rows))
    write_workbook(OUTPUT_XLSX, sheets)

    report = {
        "afterDedupAndErpExclusion": 2506,
        "excludedOkvedNotInErp": len(excluded_wrong_okved),
        "finalBroadRows": len(main_rows),
        "withOkved": sum(1 for row in main_rows if row.get("ОКВЭД")),
        "withoutOkved": sum(1 for row in main_rows if not row.get("ОКВЭД")),
        "byOkvedStatus": dict(Counter(row.get("Статус ОКВЭД") or "empty" for row in main_rows)),
        "managerSheets": {title: len(rows) for title, rows in manager_sheets.items()},
    }
    REPORT_JSON.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8-sig")
    print(json.dumps(report, ensure_ascii=False, indent=2))
    print(OUTPUT_XLSX)


if __name__ == "__main__":
    main()
