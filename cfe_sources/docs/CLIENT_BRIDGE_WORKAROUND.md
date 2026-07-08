# Клиентский мост через JSON

Проблема: сервер 1С не может достучаться до `crm.uniant.ru:443`, а локальная Windows-утилита из пользовательского сеанса может работать с Bitrix24 по webhook.

Решение:

```text
1C ERP -> JSON-файл на локальном ПК через \\tsclient\C -> B24ClientBridge.exe на локальном ПК -> Bitrix24 REST
```

## Где сохраняется JSON

Кнопка `Сохранить JSON клиентов` сначала пытается сохранить файл на локальный компьютер пользователя:

```text
C:\B24ClientExport\clients.json
```

Из RDP этот каталог доступен как:

```text
\\tsclient\C\B24ClientExport\
```

Если `\\tsclient\C` недоступен, расширение сохранит файл в резервный каталог:

```text
%USERPROFILE%\Documents\B24ClientExport\
```

Так утилиту не нужно копировать каждому менеджеру на терминальный сервер. Ее можно держать локально на компьютере пользователя в `C:\B24ClientExport`.

## Сборка утилиты

Исходники:

```text
C:\Development\Bitrix2ERP\tools\B24ClientBridge
```

Сборка:

```powershell
dotnet publish C:\Development\Bitrix2ERP\tools\B24ClientBridge\B24ClientBridge.csproj -c Release -o C:\Development\Bitrix2ERP\tools\B24ClientBridge\dist
```

Готовый exe:

```text
C:\Development\Bitrix2ERP\tools\B24ClientBridge\dist\B24ClientBridge.exe
```

## Настройка `.env`

Рядом с `B24ClientBridge.exe` создать файл `.env`:

```text
BITRIX_WEBHOOK=https://crm.uniant.ru/rest/323/...
BITRIX_DEAL_CATEGORY_NAME=Новые клиенты
BITRIX_DEAL_STAGE_NAME=Лид
BITRIX_COMPANY_EXTERNAL_ID_FIELD=UF_CRM_COMPANY_1C_GUID
BITRIX_DEAL_EXTERNAL_ID_FIELD=UF_CRM_DEAL_1C_GUID
BITRIX_DEAL_PRODUCTS_FIELD=UF_CRM_PRODUCT_GROUPS
BITRIX_DEAL_POTENTIAL_FIELD=UF_CRM_POTENTIAL
BITRIX_DEAL_ACTIVITY_TYPE_FIELD=
```

Webhook и настройки Bitrix находятся только в `.env`, не в 1С.

## Запуск

```powershell
C:\B24ClientExport\B24ClientBridge.exe --input "C:\B24ClientExport\clients.json"
```

## Формат JSON

1С формирует такой пакет:

```json
{
  "generatedAt": "2026-07-01T12:00:00",
  "periodStart": "2022-07-01T00:00:00",
  "periodEnd": "2026-07-01T23:59:59",
  "source": "1C ERP",
  "clients": [
    {
      "externalId": "uuid-1c",
      "name": "Клиент",
      "inn": "1234567890",
      "ogrn": "1234567890123",
      "okved": "46.39",
      "address": "Адрес",
      "region": "Регион",
      "manager": "Менеджер 1С",
      "lastOrderDate": "2026-03-01T00:00:00",
      "products": ["Номенклатура 1", "Номенклатура 2"],
      "revenue": 1000000,
      "kg": 500,
      "potential": "B",
      "activityType": "Оптовик",
      "phone": "",
      "email": ""
    }
  ]
}
```
