# Минимальная выгрузка клиентов ERP в JSON

Текущий вариант намеренно не подключается к Bitrix24 из 1С.

Схема:

```text
1C ERP -> JSON-файл на локальном ПК через \\tsclient\C -> B24ClientBridge.exe на локальном ПК -> Bitrix24 REST
```

В расширении остается только:

- обработка `Б24_Коннектор`;
- общий модуль `Б24_ВыгрузкаКлиентов`;
- форма обработки с кнопкой `Сохранить JSON клиентов`.

Удаляем из расширения:

- общий модуль `Б24_RESTКлиент`;
- константы webhook/воронки/стадии/пользовательских полей;
- команды проверки подключения, сохранения настроек и прямой выгрузки в Bitrix24.

Код:

| Объект 1С | Файл |
| --- | --- |
| Общий модуль `Б24_ВыгрузкаКлиентов` | `C:\Development\Bitrix2ERP\cfe_sources\src\CommonModules\B24_ClientExport.bsl` |
| Модуль формы обработки `Б24_Коннектор` | `C:\Development\Bitrix2ERP\cfe_sources\src\Forms\B24_ConnectorForm_Module.bsl` |
| Windows-мост Bitrix24 | `C:\Development\Bitrix2ERP\tools\B24ClientBridge` |

По умолчанию JSON сохраняется на локальный компьютер пользователя через RDP drive redirection:

```text
C:\B24ClientExport\clients.json
```

Из RDP этот же каталог виден как:

```text
\\tsclient\C\B24ClientExport\
```

Если редирект локального диска C отключен или запись запрещена, код автоматически сохранит файл в резервный каталог:

```text
%USERPROFILE%\Documents\B24ClientExport\
```
