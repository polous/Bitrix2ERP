import argparse
import csv
import json
import random
import re
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

try:
    from pypdf import PdfReader
except ImportError:
    PdfReader = None


ROOT = Path(__file__).resolve().parents[1]
DEFAULT_INPUT = ROOT / "clients.json"
DEFAULT_OUTPUT = ROOT / "clients.enriched.json"
DEFAULT_REPORT = ROOT / "clients.enrichment_report.json"
DEFAULT_QUEUE = ROOT / "clients.okved_queue.json"
DEFAULT_QUEUE_CSV = ROOT / "clients.okved_queue.csv"
DEFAULT_CACHE = ROOT / "tools" / ".cache" / "egrul"


USER_AGENT = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36"

try:
    sys.stdout.reconfigure(encoding="utf-8")
    sys.stderr.reconfigure(encoding="utf-8")
except Exception:
    pass


FEDERAL_NAMES = (
    "магнит", "пятерочка", "пятёрочка", "перекресток", "перекрёсток", "x5",
    "ашан", "auchan", "лента", "metro", "метро", "окей", "о'кей",
    "дикси", "верный", "светофор", "fix price", "fixprice", "глобус",
    "вкусвилл", "красное белое", "красное&белое", "к&б",
)


def request_json(url, data=None, timeout=30):
    headers = {"User-Agent": USER_AGENT}
    if data is not None:
        headers["Content-Type"] = "application/x-www-form-urlencoded; charset=UTF-8"
    req = urllib.request.Request(url, data=data, headers=headers)
    with urllib.request.urlopen(req, timeout=timeout) as response:
        raw = response.read().decode("utf-8", "ignore")
    return json.loads(raw)


def request_bytes(url, timeout=60):
    req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    with urllib.request.urlopen(req, timeout=timeout) as response:
        return response.read()


def request_text(url, timeout=30, fast_fail_rate_limit=False):
    req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    waits = [0] if fast_fail_rate_limit else [0, 20, 45, 90, 180]
    last_error = None
    for wait in waits:
        if wait:
            time.sleep(wait)
        try:
            with urllib.request.urlopen(req, timeout=timeout) as response:
                return response.read().decode("utf-8", "ignore")
        except urllib.error.HTTPError as exc:
            last_error = exc
            if exc.code != 429:
                raise
    raise last_error


def normalize_text(value):
    return re.sub(r"\s+", " ", str(value or "").replace("ё", "е").lower()).strip()


def is_rate_limit_error(error):
    text = str(error or "").lower()
    return "429" in text or "too many requests" in text or "captcha" in text


def search_nalog(inn):
    payload = urllib.parse.urlencode({"query": inn}).encode("utf-8")
    token_response = request_json("https://egrul.nalog.ru/", data=payload)
    if token_response.get("captchaRequired"):
        raise RuntimeError("ФНС запросила captcha")

    token = token_response.get("t")
    if not token:
        raise RuntimeError("ФНС не вернула токен поиска")

    result = request_json(f"https://egrul.nalog.ru/search-result/{token}")
    rows = result.get("rows") or []
    if not rows:
        return None

    return rows[0]


def download_extract_pdf(row_token):
    request_result = request_json(f"https://egrul.nalog.ru/vyp-request/{row_token}")
    extract_token = request_result.get("t")
    if not extract_token:
        raise RuntimeError("ФНС не вернула токен выписки")

    for _ in range(12):
        status = request_json(f"https://egrul.nalog.ru/vyp-status/{extract_token}")
        if status.get("status") == "ready":
            return request_bytes(f"https://egrul.nalog.ru/vyp-download/{extract_token}")
        time.sleep(1)

    raise RuntimeError("PDF выписка ФНС не подготовилась за отведенное время")


def extract_text_from_pdf(pdf_path):
    if PdfReader is None:
        raise RuntimeError("pypdf is required for FNS PDF extraction; install it or run without --enable-nalog")
    reader = PdfReader(str(pdf_path))
    parts = []
    for page in reader.pages:
        parts.append(page.extract_text() or "")
    return "\n".join(parts)


def parse_main_okved(text):
    compact = re.sub(r"[ \t]+", " ", text)

    patterns = [
        r"Сведения об основном виде деятельности.*?Код и наименование вида деятельности\s+([0-9]{2}(?:\.[0-9]{1,2}){0,3})\s+([^\n]+)",
        r"Основной вид деятельности.*?([0-9]{2}(?:\.[0-9]{1,2}){0,3})\s+([^\n]+)",
        r"Код и наименование вида деятельности\s+([0-9]{2}(?:\.[0-9]{1,2}){0,3})\s+([^\n]+)",
    ]

    for pattern in patterns:
        match = re.search(pattern, compact, re.IGNORECASE | re.DOTALL)
        if match:
            code = match.group(1).strip()
            name = re.sub(r"\s+", " ", match.group(2)).strip(" .;")
            name = re.split(r"\s+(?:ГРН|Дата внесения|Сведения о дополнительных)", name)[0].strip(" .;")
            return code, name

    code_match = re.search(r"\b([0-9]{2}(?:\.[0-9]{1,2}){1,3})\b", compact)
    if code_match:
        return code_match.group(1), ""

    return "", ""


def parse_checko_okved(html_text):
    pattern = (
        r'<div class="fw-700">Вид деятельности</div>\s*'
        r'<div><a[^>]*>(.*?)</a><span[^>]*>([0-9]{2}(?:\.[0-9]{1,2}){0,3})</span>'
    )
    match = re.search(pattern, html_text, re.IGNORECASE | re.DOTALL)
    if not match:
        return "", ""

    name = re.sub(r"<[^>]+>", " ", match.group(1))
    name = re.sub(r"\s+", " ", name).strip()
    return match.group(2).strip(), name


def parse_saby_okved(html_text):
    text = re.sub(r"<[^>]+>", " ", html_text)
    text = re.sub(r"\s+", " ", text)
    match = re.search(
        r"ОКВЭД\s+([0-9]{2}(?:\.[0-9]{1,2}){0,3})\s*\(([^)]+)\)",
        text,
        re.IGNORECASE,
    )
    if not match:
        return "", ""

    name = re.sub(r"\s+", " ", match.group(2)).strip()
    return match.group(1).strip(), name


def parse_tbank_okved(html_text):
    match = re.search(
        r'"okvedSummary"\s*:\s*\{[\s\S]*?"main"\s*:\s*\[\s*\{'
        r'"code"\s*:\s*"(?P<code>[0-9]{2}(?:\.[0-9]{1,2}){0,3})"\s*,'
        r'\s*"description"\s*:\s*"(?P<name>[^"]+)"',
        html_text,
        re.IGNORECASE,
    )
    if not match:
        return "", ""

    name = re.sub(r"\s+", " ", match.group("name")).strip()
    return match.group("code").strip(), name


def parse_tochka_okved(html_text):
    text = re.sub(r"<[^>]+>", " ", html_text)
    text = re.sub(r"\s+", " ", text)
    match = re.search(
        r"Основной\s+ОКВЭД\s+(?P<code>[0-9]{2}(?:\.[0-9]{1,2}){0,3})\s+"
        r"(?P<name>.+?)\s+(?:Дополнительные|Контакты|Реквизиты|Финансы)",
        text,
        re.IGNORECASE,
    )
    if not match:
        return "", ""

    return match.group("code").strip(), match.group("name").strip(" .;")


def parse_companium_okved(html_text):
    text = re.sub(r"<[^>]+>", " ", html_text)
    text = re.sub(r"\s+", " ", text)
    match = re.search(
        r"по кодам ОКВЭД-2\s+(?P<code>[0-9]{2}(?:\.[0-9]{1,2}){0,3})\s+"
        r"(?P<name>.+?)\s+Основной",
        text,
        re.IGNORECASE,
    )
    if not match:
        match = re.search(
            r"Основной вид деятельности\s+(?P<code>[0-9]{2}(?:\.[0-9]{1,2}){0,3})\s+"
            r"(?P<name>.+?)\s+(?:Дополнительные|Руководитель|Учредители)",
            text,
            re.IGNORECASE,
        )
    if not match:
        return "", ""

    return match.group("code").strip(), match.group("name").strip(" .;")


def fetch_tbank(client, cache_dir, fast_fail_rate_limit=False):
    ogrn = str(client.get("ogrn") or "").strip()
    if not ogrn:
        return "", "", ""

    html_path = cache_dir / f"tbank_{ogrn}.html"
    if html_path.exists():
        html_text = html_path.read_text(encoding="utf-8", errors="ignore")
    else:
        url = f"https://www.tbank.ru/business/contractor/legal/{urllib.parse.quote(ogrn)}/"
        html_text = request_text(url, timeout=45, fast_fail_rate_limit=fast_fail_rate_limit)
        html_path.write_text(html_text, encoding="utf-8")

    okved_code, okved_name = parse_tbank_okved(html_text)
    return okved_code, okved_name, "tbank.ru"


def fetch_tochka(client, cache_dir, fast_fail_rate_limit=False):
    ogrn = str(client.get("ogrn") or "").strip()
    if not ogrn:
        return "", "", ""

    html_path = cache_dir / f"tochka_{ogrn}.html"
    if html_path.exists():
        html_text = html_path.read_text(encoding="utf-8", errors="ignore")
    else:
        url = f"https://check.tochka.com/company/{urllib.parse.quote(ogrn)}/"
        html_text = request_text(url, timeout=45, fast_fail_rate_limit=fast_fail_rate_limit)
        html_path.write_text(html_text, encoding="utf-8")

    okved_code, okved_name = parse_tochka_okved(html_text)
    return okved_code, okved_name, "check.tochka.com"


def fetch_companium(client, cache_dir, fast_fail_rate_limit=False):
    ogrn = str(client.get("ogrn") or "").strip()
    if not ogrn:
        return "", "", ""

    html_path = cache_dir / f"companium_{ogrn}.html"
    if html_path.exists():
        html_text = html_path.read_text(encoding="utf-8", errors="ignore")
    else:
        url = f"https://companium.ru/id/{urllib.parse.quote(ogrn)}"
        html_text = request_text(url, timeout=45, fast_fail_rate_limit=fast_fail_rate_limit)
        html_path.write_text(html_text, encoding="utf-8")

    okved_code, okved_name = parse_companium_okved(html_text)
    return okved_code, okved_name, "companium.ru"


def fetch_saby(client, cache_dir, fast_fail_rate_limit=False):
    inn = str(client.get("inn") or "").strip()
    if not inn:
        return "", "", ""

    html_path = cache_dir / f"saby_{inn}.html"
    if html_path.exists():
        html_text = html_path.read_text(encoding="utf-8", errors="ignore")
    else:
        url = f"https://saby.ru/profile/{urllib.parse.quote(inn)}"
        html_text = request_text(url, timeout=45, fast_fail_rate_limit=fast_fail_rate_limit)
        html_path.write_text(html_text, encoding="utf-8")

    okved_code, okved_name = parse_saby_okved(html_text)
    return okved_code, okved_name, "saby.ru"


def fetch_checko(client, cache_dir, fast_fail_rate_limit=False):
    inn = str(client.get("inn") or "").strip()
    ogrn = str(client.get("ogrn") or "").strip()
    key = ogrn or inn
    if not key:
        return "", "", ""

    html_path = cache_dir / f"checko_{key}.html"
    if html_path.exists():
        html_text = html_path.read_text(encoding="utf-8", errors="ignore")
    else:
        if ogrn:
            url = f"https://checko.ru/company/{urllib.parse.quote(ogrn)}"
        else:
            url = f"https://checko.ru/search?query={urllib.parse.quote(inn)}"
        html_text = request_text(url, fast_fail_rate_limit=fast_fail_rate_limit)
        html_path.write_text(html_text, encoding="utf-8")

    okved_code, okved_name = parse_checko_okved(html_text)
    return okved_code, okved_name, "checko.ru"


def classify_activity(client, okved_code, okved_name):
    inn = str(client.get("inn") or "").strip()
    products = client.get("products") or []
    name_text = normalize_text(client.get("name", ""))
    text = normalize_text(
        " ".join([
            client.get("name", ""),
            okved_name,
            " ".join(products),
        ])
    )
    code2 = (okved_code or "")[:2]

    if any(name in name_text for name in FEDERAL_NAMES):
        return "Федеральная сеть", "high"

    if any(x in text for x in ("дистриб", "дистрибуц", "торговый дом", " тд ", " т.д.", "тдк", "бтд", "trade", "трейд")):
        return "Дистрибьютор", "medium"

    if code2 == "46":
        if any(x in text for x in ("дистриб", "торговый дом", " тд ", "трейд", "trade")):
            return "Дистрибьютор", "medium"
        return "Оптовик", "high"

    if code2 == "47":
        return "Региональная сеть", "high"

    if code2 == "56":
        return "HoReCa", "high"

    if code2 in {"10", "11", "03", "01"}:
        return "Производитель", "medium"

    if code2 in {"49", "52", "53"}:
        return "Логистика", "medium"

    if any(x in text for x in ("опт", "оптов", "продторг", "пищеторг", "торг", "база", "снаб", "поставка", "поставщик", "алко", " тк ", "тк ", "торговая компания")):
        return "Оптовик", "medium"

    if any(x in text for x in ("супермаркет", "гипермаркет", "маркет", "магазин", "универсам", "гастроном", "розниц", "ритейл", "сеть")):
        return "Региональная сеть", "medium"

    if any(x in text for x in ("ресторан", "кафе", "бар", "столовая", "общепит", "кейтеринг", "отель", "гостиниц")):
        return "HoReCa", "medium"

    if any(x in text for x in ("производ", "завод", "фабрик", "мк", "мясокомбинат", "хлебокомбинат")):
        return "Производитель", "medium"

    if len(inn) == 12 or not any(x in text for x in ("ооо", "ао", "пао", "зао", "тоо", "осоо")):
        return "Розница / ИП", "low"

    if products:
        return "Оптовик", "low"

    return "Не определен", "low"


def enrich_one(client, cache_dir, delay, offline=False, fast_fail_rate_limit=False, enable_nalog=False):
    inn = str(client.get("inn") or "").strip()
    result = {
        "inn": inn,
        "source": "",
        "okved": "",
        "okvedName": "",
        "okvedStatus": "pending",
        "activityType": "Не определен",
        "activityConfidence": "low",
        "error": "",
    }

    if not inn:
        activity, confidence = classify_activity(client, "", "")
        result.update({
            "activityType": activity,
            "activityConfidence": confidence,
            "source": "local_rules",
            "okvedStatus": "not_applicable_no_russian_identifier",
        })
        return result

    cache_json = cache_dir / f"{inn}.json"
    cache_pdf = cache_dir / f"{inn}.pdf"

    try:
        if offline:
            okved_code = ""
            okved_name = ""
            source = "local_rules"
            okved_status = "not_found"
            if cache_json.exists():
                cached = json.loads(cache_json.read_text(encoding="utf-8"))
                okved_code = cached.get("okved") or ""
                okved_name = cached.get("okvedName") or ""
                if okved_code:
                    source = cached.get("source") or "cache"
                    okved_status = "found"
                elif cached.get("okvedStatus"):
                    source = cached.get("source") or source
                    okved_status = cached.get("okvedStatus")
            activity, confidence = classify_activity(client, okved_code, okved_name)
            result.update({
                "source": source,
                "okved": okved_code,
                "okvedName": okved_name,
                "okvedStatus": okved_status,
                "activityType": activity,
                "activityConfidence": confidence,
            })
            return result

        if cache_json.exists():
            cached = json.loads(cache_json.read_text(encoding="utf-8"))
            if cached.get("okved") or not cached.get("error"):
                result.update(cached)
                return result

        okved_code = ""
        okved_name = ""
        source = ""
        source_errors = []
        for fetcher in (fetch_saby, fetch_tbank, fetch_tochka, fetch_companium, fetch_checko):
            try:
                okved_code, okved_name, source = fetcher(client, cache_dir, fast_fail_rate_limit)
            except Exception as exc:
                source_errors.append(f"{fetcher.__name__}: {exc}")
                continue
            if okved_code:
                break
        if okved_code:
            activity, confidence = classify_activity(client, okved_code, okved_name)
            result.update({
                "source": source,
                "okved": okved_code,
                "okvedName": okved_name,
                "okvedStatus": "found",
                "activityType": activity,
                "activityConfidence": confidence,
            })
            cache_json.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
            time.sleep(delay)
            return result

        if enable_nalog:
            row = search_nalog(inn)
            if row:
                if not cache_pdf.exists():
                    cache_pdf.write_bytes(download_extract_pdf(row["t"]))

                text = extract_text_from_pdf(cache_pdf)
                okved_code, okved_name = parse_main_okved(text)
                if okved_code:
                    activity, confidence = classify_activity(client, okved_code, okved_name)
                    result.update({
                        "source": "egrul.nalog.ru",
                        "okved": okved_code,
                        "okvedName": okved_name,
                        "okvedStatus": "found",
                        "activityType": activity,
                        "activityConfidence": confidence,
                    })
                    cache_json.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
                    time.sleep(delay)
                    return result

        activity, confidence = classify_activity(client, "", "")
        result.update({
            "source": "local_rules",
            "activityType": activity,
            "activityConfidence": confidence,
            "okvedStatus": "not_found",
            "error": "; ".join(source_errors) if source_errors else "okved_not_found",
        })
        cache_json.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
        time.sleep(delay)
        return result
    except Exception as exc:
        activity, confidence = classify_activity(client, "", "")
        result.update({
            "source": "local_rules",
            "activityType": activity,
            "activityConfidence": confidence,
            "okvedStatus": "rate_limited" if is_rate_limit_error(exc) else "error",
            "error": str(exc),
            "rateLimited": is_rate_limit_error(exc),
        })
        if "429" not in str(exc):
            cache_json.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
        time.sleep(delay)
        return result


def cache_has_okved(cache_dir, inn):
    cache_json = cache_dir / f"{inn}.json"
    if not cache_json.exists():
        return False
    try:
        cached = json.loads(cache_json.read_text(encoding="utf-8"))
        return bool(cached.get("okved"))
    except Exception:
        return False


def cache_has_terminal_okved_status(cache_dir, inn):
    cache_json = cache_dir / f"{inn}.json"
    if not cache_json.exists():
        return False
    try:
        cached = json.loads(cache_json.read_text(encoding="utf-8"))
        status = cached.get("okvedStatus") or ""
        return status.startswith("not_applicable") or status in {"not_found", "not_found_verified"}
    except Exception:
        return False


def build_okved_queue(clients, cache_dir):
    queue = []
    for index, client in enumerate(clients):
        inn = str(client.get("inn") or "").strip()
        okved = str(client.get("okved") or "").strip()
        if not inn or okved or cache_has_okved(cache_dir, inn) or cache_has_terminal_okved_status(cache_dir, inn):
            continue

        queue.append({
            "index": index,
            "name": client.get("name") or "",
            "inn": inn,
            "kpp": client.get("kpp") or "",
            "ogrn": client.get("ogrn") or "",
            "currentActivityType": client.get("activityType") or "",
            "revenue": client.get("revenue") or 0,
            "kg": client.get("kg") or 0,
            "sourcePriority": ["checko.ru", "egrul.nalog.ru"],
        })

    queue.sort(key=lambda item: (0 if item["ogrn"] else 1, -float(item["revenue"] or 0), item["name"]))
    return queue


def write_queue_files(queue, json_path, csv_path):
    payload = {
        "generatedAt": time.strftime("%Y-%m-%dT%H:%M:%S"),
        "count": len(queue),
        "items": queue,
    }
    json_path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")

    with csv_path.open("w", encoding="utf-8-sig", newline="") as file:
        writer = csv.DictWriter(
            file,
            fieldnames=["index", "name", "inn", "kpp", "ogrn", "currentActivityType", "revenue", "kg"],
            extrasaction="ignore",
            delimiter=";",
        )
        writer.writeheader()
        writer.writerows(queue)


def load_queue_indexes(queue_path):
    payload = json.loads(queue_path.read_text(encoding="utf-8-sig"))
    return [int(item["index"]) for item in payload.get("items", [])]


def smart_delay(delay_min, delay_max):
    if delay_max <= 0 and delay_min <= 0:
        return 0
    if delay_max < delay_min:
        delay_max = delay_min
    delay = random.uniform(delay_min, delay_max)
    time.sleep(delay)
    return delay


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--input", default=str(DEFAULT_INPUT))
    parser.add_argument("--output", default=str(DEFAULT_OUTPUT))
    parser.add_argument("--report", default=str(DEFAULT_REPORT))
    parser.add_argument("--cache", default=str(DEFAULT_CACHE))
    parser.add_argument("--queue", default=str(DEFAULT_QUEUE))
    parser.add_argument("--queue-csv", default=str(DEFAULT_QUEUE_CSV))
    parser.add_argument("--limit", type=int, default=0)
    parser.add_argument("--delay", type=float, default=0.25)
    parser.add_argument("--delay-min", type=float, default=0)
    parser.add_argument("--delay-max", type=float, default=0)
    parser.add_argument("--build-queue", action="store_true")
    parser.add_argument("--use-queue", action="store_true")
    parser.add_argument("--batch-size", type=int, default=0)
    parser.add_argument("--stop-on-rate-limit", action="store_true")
    parser.add_argument("--fast-fail-rate-limit", action="store_true")
    parser.add_argument("--enable-nalog", action="store_true")
    parser.add_argument("--offline", action="store_true")
    args = parser.parse_args()

    input_path = Path(args.input)
    output_path = Path(args.output)
    report_path = Path(args.report)
    cache_dir = Path(args.cache)
    cache_dir.mkdir(parents=True, exist_ok=True)

    payload = json.loads(input_path.read_text(encoding="utf-8-sig"))
    clients = payload.get("clients", [])

    queue_path = Path(args.queue)
    queue_csv_path = Path(args.queue_csv)
    if args.build_queue:
        queue = build_okved_queue(clients, cache_dir)
        write_queue_files(queue, queue_path, queue_csv_path)
        print(json.dumps({
            "queue": str(queue_path),
            "queueCsv": str(queue_csv_path),
            "count": len(queue),
        }, ensure_ascii=False, indent=2))
        return

    if args.use_queue:
        indexes = load_queue_indexes(queue_path)
        if args.batch_size > 0:
            indexes = indexes[:args.batch_size]
        target_clients = [clients[index] for index in indexes if 0 <= index < len(clients)]
    else:
        target_clients = clients if args.limit <= 0 else clients[: args.limit]

    stats = {
        "total": len(clients),
        "processed": 0,
        "withInn": 0,
        "okvedFound": 0,
        "activityDefined": 0,
        "errors": 0,
        "byActivity": {},
        "byOkvedStatus": {},
    }

    for index, client in enumerate(target_clients, start=1):
        print(f"Processing {index}/{len(target_clients)}: {client.get('inn')} {client.get('name')}", flush=True)
        enrichment = enrich_one(
            client,
            cache_dir,
            args.delay,
            args.offline,
            args.fast_fail_rate_limit,
            args.enable_nalog,
        )

        if args.stop_on_rate_limit and enrichment.get("rateLimited"):
            print(f"Rate limit detected on {client.get('inn')}: {enrichment.get('error')}", flush=True)
            break

        client["okved"] = enrichment["okved"]
        client["okvedName"] = enrichment["okvedName"]
        client["okvedStatus"] = enrichment.get("okvedStatus") or ("found" if enrichment["okved"] else "pending")
        client["activityType"] = enrichment["activityType"]
        client["activityConfidence"] = enrichment["activityConfidence"]
        client["enrichmentSource"] = enrichment["source"]
        if enrichment.get("error"):
            client["enrichmentError"] = enrichment["error"]
        elif "enrichmentError" in client:
            del client["enrichmentError"]

        stats["processed"] += 1
        if enrichment["inn"]:
            stats["withInn"] += 1
        if enrichment["okved"]:
            stats["okvedFound"] += 1
        if enrichment["activityType"] != "Не определен":
            stats["activityDefined"] += 1
        if enrichment.get("error"):
            stats["errors"] += 1
        activity = enrichment["activityType"]
        stats["byActivity"][activity] = stats["byActivity"].get(activity, 0) + 1
        okved_status = enrichment.get("okvedStatus") or ("found" if enrichment.get("okved") else "pending")
        stats["byOkvedStatus"][okved_status] = stats["byOkvedStatus"].get(okved_status, 0) + 1

        if index == 1 or index % 25 == 0 or index == len(target_clients):
            print(
                f"{index}/{len(target_clients)}: okved={stats['okvedFound']} "
                f"activity={stats['activityDefined']} errors={stats['errors']}",
                flush=True,
            )

        if args.delay_min > 0 or args.delay_max > 0:
            smart_delay(args.delay_min, args.delay_max)

    output_path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    report_path.write_text(json.dumps(stats, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps(stats, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
