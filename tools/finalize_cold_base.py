import json
from collections import Counter
from pathlib import Path

from openpyxl import Workbook, load_workbook
from openpyxl.styles import Alignment, Font, PatternFill
from openpyxl.utils import get_column_letter


ROOT = Path(__file__).resolve().parents[1]
PIPELINE = ROOT / "work" / "cold_pipeline"
ERP_JSON = ROOT / "clients.enriched.json"
STAGE1_XLSX = PIPELINE / "cold_base_stage1_cleaned.xlsx"
STAGE2_XLSX = PIPELINE / "cold_base_stage2_identifiers.xlsx"
ENRICHED_JSON = PIPELINE / "cold_clients_enriched_identified_offline.json"
OUTPUT_XLSX = PIPELINE / "cold_base_final_target_okved.xlsx"
REPORT_JSON = PIPELINE / "cold_base_final_report.json"


def load_erp_okveds():
    clients = json.loads(ERP_JSON.read_text(encoding="utf-8-sig")).get("clients", [])
    return {str(client.get("okved") or "").strip() for client in clients if str(client.get("okved") or "").strip()}


def read_sheet(path, sheet_name):
    workbook = load_workbook(path, data_only=True)
    sheet = workbook[sheet_name]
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


def write_workbook(path, sheets):
    path.parent.mkdir(parents=True, exist_ok=True)
    workbook = Workbook()
    workbook.remove(workbook.active)
    header_fill = PatternFill("solid", fgColor="1F4E78")
    header_font = Font(color="FFFFFF", bold=True)
    summary_fill = PatternFill("solid", fgColor="E2F0D9")

    for title, headers, rows in sheets:
        sheet = workbook.create_sheet(title[:31])
        sheet.append(headers)
        for row in rows:
            sheet.append([row.get(header, "") for header in headers])
        if rows or headers:
            for cell in sheet[1]:
                cell.fill = summary_fill if title == "Сводка" else header_fill
                cell.font = header_font if title != "Сводка" else Font(bold=True)
                cell.alignment = Alignment(wrap_text=True, vertical="top")
            sheet.freeze_panes = "A2"
            sheet.auto_filter.ref = sheet.dimensions
        for index, header in enumerate(headers, start=1):
            max_len = len(str(header))
            for column in sheet.iter_cols(min_col=index, max_col=index, min_row=2, max_row=min(sheet.max_row, 250), values_only=True):
                for value in column:
                    max_len = max(max_len, len(str(value or "")) if value is not None else 0)
            sheet.column_dimensions[get_column_letter(index)].width = min(max(max_len + 2, 10), 50)
    workbook.save(path)


def main():
    erp_okveds = load_erp_okveds()
    stage_headers, stage_rows = read_sheet(STAGE2_XLSX, "С найденными ИНН")
    _, candidates = read_sheet(STAGE2_XLSX, "Кандидаты ФНС")
    _, duplicates = read_sheet(STAGE1_XLSX, "Исключены как дубли")
    _, erp_overlaps = read_sheet(STAGE1_XLSX, "Исключены пересечение 1С")
    enriched_by_row = load_enrichment()

    final_rows = []
    excluded_rows = []
    for row in stage_rows:
        source_row = str(row.get("_sourceRow") or "")
        enriched = enriched_by_row.get(source_row, {})
        okved = str(enriched.get("okved") or "").strip()
        okved_name = enriched.get("okvedName") or ""
        status = enriched.get("okvedStatus") or ""
        out = dict(row)
        out["finalInn"] = enriched.get("inn") or row.get("_foundInn") or row.get("ИНН") or ""
        out["finalOgrn"] = enriched.get("ogrn") or row.get("_foundOgrn") or ""
        out["okved"] = okved
        out["okvedName"] = okved_name
        out["okvedStatus"] = status
        out["activityType"] = enriched.get("activityType") or ""
        out["activityConfidence"] = enriched.get("activityConfidence") or ""
        out["enrichmentSource"] = enriched.get("enrichmentSource") or ""
        out["enrichmentError"] = enriched.get("enrichmentError") or ""

        if okved and okved in erp_okveds:
            out["finalDecision"] = "target_okved_in_erp"
            final_rows.append(out)
        else:
            if not okved:
                out["finalDecision"] = f"excluded_no_okved:{status or 'empty'}"
            else:
                out["finalDecision"] = "excluded_okved_not_in_erp"
            excluded_rows.append(out)

    final_headers = stage_headers + [
        "finalInn",
        "finalOgrn",
        "okved",
        "okvedName",
        "okvedStatus",
        "activityType",
        "activityConfidence",
        "enrichmentSource",
        "enrichmentError",
        "finalDecision",
    ]
    candidate_headers = [
        "_sourceRow",
        "Название компании",
        "_query",
        "_candidateInn",
        "_candidateOgrn",
        "_candidateName",
        "_candidateScore",
        "_acceptedStatus",
    ]
    duplicate_headers = list(duplicates[0].keys()) if duplicates else []
    overlap_headers = list(erp_overlaps[0].keys()) if erp_overlaps else []

    report = {
        "stage1SourceRows": 4070,
        "duplicatesRemoved": len(duplicates),
        "erpOverlapsRemoved": len(erp_overlaps),
        "afterDedupAndErpExclusion": len(stage_rows),
        "finalTargetRows": len(final_rows),
        "excludedAfterOkvedFilter": len(excluded_rows),
        "targetByActivity": dict(Counter(row.get("activityType") for row in final_rows)),
        "targetByOkved": dict(Counter(row.get("okved") for row in final_rows).most_common()),
        "excludedReasons": dict(Counter(row.get("finalDecision") for row in excluded_rows)),
    }
    summary_rows = [
        {"Показатель": "Исходных строк в холодной базе", "Значение": report["stage1SourceRows"]},
        {"Показатель": "Удалено дублей", "Значение": report["duplicatesRemoved"]},
        {"Показатель": "Удалено пересечений с 1С", "Значение": report["erpOverlapsRemoved"]},
        {"Показатель": "Осталось после дедупликации и 1С", "Значение": report["afterDedupAndErpExclusion"]},
        {"Показатель": "Финально целевых по ОКВЭДам 1С", "Значение": report["finalTargetRows"]},
        {"Показатель": "Исключено после ОКВЭД-фильтра", "Значение": report["excludedAfterOkvedFilter"]},
    ]

    write_workbook(
        OUTPUT_XLSX,
        [
            ("Сводка", ["Показатель", "Значение"], summary_rows),
            ("Целевые клиенты", final_headers, final_rows),
            ("Исключены после ОКВЭД", final_headers, excluded_rows),
            ("Кандидаты ФНС", candidate_headers, candidates),
            ("Исключены дубли", duplicate_headers, duplicates),
            ("Исключены пересечение 1С", overlap_headers, erp_overlaps),
        ],
    )
    REPORT_JSON.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8-sig")
    print(json.dumps(report, ensure_ascii=False, indent=2))
    print(OUTPUT_XLSX)


if __name__ == "__main__":
    main()
