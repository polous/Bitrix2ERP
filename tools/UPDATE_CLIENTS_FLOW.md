# Обновление clients.enriched.json из актуальной 1С

## Задача

Актуальная база 1С выгружается в файл вида `clients_actualBD_07072026.json`.
Скрипт `update_enriched_clients.py` берет свежую выгрузку, старый `clients.enriched.json`,
обновляет коммерческие поля у существующих клиентов и добавляет новых клиентов.
ОКВЭДы и классификация старых клиентов сохраняются, новые клиенты обогащаются через
тот же механизм, что использовался раньше в `enrich_clients.py`.

## Быстрый запуск

1. Положить свежую выгрузку в корень проекта с именем `clients_actual*.json`.
2. Запустить:

```bat
tools\update_actual_clients.bat
```

Батник автоматически возьмет самый свежий `clients_actual*.json`, сделает бэкап
текущего `clients.enriched.json`, обновит его и запишет отчет в
`clients.actual.enrichment_report.json`.

## Ручной запуск

```bat
python tools\update_enriched_clients.py ^
  --actual clients_actualBD_07072026.json ^
  --base-enriched clients.enriched.json ^
  --output clients.enriched.json ^
  --report clients.actual.enrichment_report.json ^
  --enrich-scope new ^
  --fast-fail-rate-limit ^
  --stop-on-rate-limit ^
  --backup
```

Для теста без перезаписи основного файла:

```bat
python tools\update_enriched_clients.py ^
  --actual clients_actualBD_07072026.json ^
  --output clients.actual.enriched.json ^
  --enrich-scope new ^
  --fast-fail-rate-limit
```

## Режимы обогащения

- `--enrich-scope new` - обогащать только клиентов, которых не было в прошлой версии.
- `--enrich-scope missing` - обогащать новых и всех старых клиентов без ОКВЭД.
- `--enrich-scope none` - только слить данные, без интернет-поиска ОКВЭД.
- `--offline` - использовать только локальный кэш ОКВЭД.
- `--enable-nalog` - разрешить медленный fallback через выписку ФНС.

## Правило слияния

- `lastOrderDate`, `products`, `revenue`, `kg`, `potential`, `manager`, `address`,
  `region` обновляются из актуальной выгрузки.
- `okved`, `okvedName`, `okvedStatus`, `activityType`, `activityConfidence`,
  `enrichmentSource` сохраняются из старого `clients.enriched.json`, если клиент уже был.
- `inn`, `ogrn`, `phone`, `email` не затираются пустыми значениями из новой выгрузки.
