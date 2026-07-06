using System.Net.Http.Headers;
using System.Text;
using System.Text.Encodings.Web;
using System.Text.Json;
using System.Text.Json.Serialization;

var exitCode = await App.RunAsync(args);
return exitCode;

internal static class App
{
    internal static readonly JsonSerializerOptions JsonOptions = new()
    {
        PropertyNameCaseInsensitive = true,
        WriteIndented = true,
        Encoder = JavaScriptEncoder.UnsafeRelaxedJsonEscaping,
        DefaultIgnoreCondition = JsonIgnoreCondition.WhenWritingNull
    };

    public static async Task<int> RunAsync(string[] args)
    {
        try
        {
            if (args.Length == 0 || args.Contains("--help", StringComparer.OrdinalIgnoreCase))
            {
                PrintHelp();
                return args.Length == 0 ? 2 : 0;
            }

            var inputPath = GetArg(args, "--input") ?? args.FirstOrDefault(x => !x.StartsWith("--"));
            if (string.IsNullOrWhiteSpace(inputPath) || !File.Exists(inputPath))
            {
                Console.Error.WriteLine("Не найден входной JSON-файл. Укажите --input <file>.");
                return 2;
            }

            var env = LoadEnv(Path.Combine(AppContext.BaseDirectory, ".env"));
            var webhook = GetArg(args, "--webhook") ?? GetEnv(env, "BITRIX_WEBHOOK");
            if (string.IsNullOrWhiteSpace(webhook))
            {
                Console.Error.WriteLine("Не задан webhook. Создайте .env рядом с exe: BITRIX_WEBHOOK=https://...");
                return 2;
            }

            var settings = ExportSettings.FromEnv(env);
            var payload = JsonSerializer.Deserialize<ExportPayload>(await File.ReadAllTextAsync(inputPath, Encoding.UTF8), JsonOptions)
                ?? throw new InvalidOperationException("Не удалось прочитать JSON выгрузки.");
            payload.Clients ??= [];

            var client = new BitrixClient(webhook);
            var categoryId = await ResolveCategoryIdAsync(client, settings.DealCategoryName);
            var stageId = await ResolveStageIdAsync(client, categoryId, settings.DealStageName);

            Console.WriteLine($"Файл: {inputPath}");
            Console.WriteLine($"Клиентов: {payload.Clients.Count}");
            Console.WriteLine($"Воронка: {settings.DealCategoryName} -> {categoryId}");
            Console.WriteLine($"Этап: {settings.DealStageName} -> {stageId}");

            var createdCompanies = 0;
            var createdDeals = 0;
            var updatedDeals = 0;

            foreach (var row in payload.Clients.Where(x => !string.IsNullOrWhiteSpace(x.Name)))
            {
                var companyId = await FindCompanyAsync(client, row, settings);
                if (companyId == 0)
                {
                    companyId = await CreateCompanyAsync(client, row, settings);
                    createdCompanies++;
                    Console.WriteLine($"Компания создана #{companyId}: {row.Name}");
                }

                var dealId = await FindDealAsync(client, row, settings, categoryId);
                if (dealId == 0)
                {
                    dealId = await CreateDealAsync(client, row, settings, categoryId, stageId, companyId);
                    createdDeals++;
                    Console.WriteLine($"Сделка создана #{dealId}: {row.Name}");
                }
                else
                {
                    await UpdateDealAsync(client, row, settings, dealId, companyId);
                    updatedDeals++;
                    Console.WriteLine($"Сделка обновлена #{dealId}: {row.Name}");
                }
            }

            Console.WriteLine($"Готово. Компаний создано: {createdCompanies}; сделок создано: {createdDeals}; сделок обновлено: {updatedDeals}.");
            return 0;
        }
        catch (Exception ex)
        {
            Console.Error.WriteLine(ex.ToString());
            return 1;
        }
    }

    private static async Task<int> ResolveCategoryIdAsync(BitrixClient client, string categoryName)
    {
        if (string.IsNullOrWhiteSpace(categoryName))
        {
            return 0;
        }

        using var doc = await client.CallAsync("crm.dealcategory.list", new { });
        if (!doc.RootElement.TryGetProperty("result", out var result) || result.ValueKind != JsonValueKind.Array)
        {
            return 0;
        }

        foreach (var item in result.EnumerateArray())
        {
            var name = GetString(item, "NAME");
            if (Normalize(name) == Normalize(categoryName) && int.TryParse(GetString(item, "ID"), out var id))
            {
                return id;
            }
        }

        return 0;
    }

    private static async Task<string> ResolveStageIdAsync(BitrixClient client, int categoryId, string stageName)
    {
        var entityId = categoryId > 0 ? $"DEAL_STAGE_{categoryId}" : "DEAL_STAGE";
        using var doc = await client.CallAsync("crm.status.list", new
        {
            filter = new Dictionary<string, string> { ["ENTITY_ID"] = entityId }
        });

        if (doc.RootElement.TryGetProperty("result", out var result) && result.ValueKind == JsonValueKind.Array)
        {
            foreach (var item in result.EnumerateArray())
            {
                var name = GetString(item, "NAME");
                var id = GetString(item, "STATUS_ID");
                if (Normalize(name) == Normalize(stageName) && !string.IsNullOrWhiteSpace(id))
                {
                    return id;
                }
            }
        }

        return categoryId > 0 ? $"C{categoryId}:NEW" : "NEW";
    }

    private static async Task<int> FindCompanyAsync(BitrixClient client, ClientRow row, ExportSettings settings)
    {
        if (!string.IsNullOrWhiteSpace(settings.CompanyExternalIdField) && !string.IsNullOrWhiteSpace(row.ExternalId))
        {
            var id = await FirstIdAsync(client, "crm.company.list", new
            {
                filter = new Dictionary<string, object?> { [settings.CompanyExternalIdField] = row.ExternalId },
                select = new[] { "ID" }
            });
            if (id > 0)
            {
                return id;
            }
        }

        return await FirstIdAsync(client, "crm.company.list", new
        {
            filter = new Dictionary<string, string> { ["=TITLE"] = row.Name },
            select = new[] { "ID" }
        });
    }

    private static async Task<int> CreateCompanyAsync(BitrixClient client, ClientRow row, ExportSettings settings)
    {
        var fields = new Dictionary<string, object?>
        {
            ["TITLE"] = row.Name,
            ["ADDRESS"] = row.Address,
            ["ADDRESS_REGION"] = row.Region,
            ["COMMENTS"] = BuildCompanyComment(row)
        };
        AddCustom(fields, settings.CompanyExternalIdField, row.ExternalId);

        using var doc = await client.CallAsync("crm.company.add", new { fields });
        return GetIntResult(doc);
    }

    private static async Task<int> FindDealAsync(BitrixClient client, ClientRow row, ExportSettings settings, int categoryId)
    {
        if (string.IsNullOrWhiteSpace(settings.DealExternalIdField) || string.IsNullOrWhiteSpace(row.ExternalId))
        {
            return 0;
        }

        return await FirstIdAsync(client, "crm.deal.list", new
        {
            filter = new Dictionary<string, object?>
            {
                [settings.DealExternalIdField] = row.ExternalId,
                ["CATEGORY_ID"] = categoryId
            },
            select = new[] { "ID" }
        });
    }

    private static async Task<int> CreateDealAsync(BitrixClient client, ClientRow row, ExportSettings settings, int categoryId, string stageId, int companyId)
    {
        var fields = BuildDealFields(row, settings, companyId);
        fields["TITLE"] = $"Развитие клиента: {row.Name}";
        fields["CATEGORY_ID"] = categoryId;
        fields["STAGE_ID"] = stageId;
        fields["OPENED"] = "Y";

        using var doc = await client.CallAsync("crm.deal.add", new { fields });
        return GetIntResult(doc);
    }

    private static async Task UpdateDealAsync(BitrixClient client, ClientRow row, ExportSettings settings, int dealId, int companyId)
    {
        var fields = BuildDealFields(row, settings, companyId);
        await client.CallAsync("crm.deal.update", new { id = dealId, fields });
    }

    private static Dictionary<string, object?> BuildDealFields(ClientRow row, ExportSettings settings, int companyId)
    {
        var fields = new Dictionary<string, object?>
        {
            ["COMPANY_ID"] = companyId,
            ["OPPORTUNITY"] = row.Revenue,
            ["COMMENTS"] = BuildDealComment(row)
        };
        AddCustom(fields, settings.DealExternalIdField, row.ExternalId);
        AddCustom(fields, settings.DealProductsField, string.Join(", ", row.EffectiveProducts));
        AddCustom(fields, settings.DealPotentialField, row.Potential);
        AddCustom(fields, settings.DealActivityTypeField, row.ActivityType);
        return fields;
    }

    private static string BuildCompanyComment(ClientRow row) =>
        $"Импортировано из 1С ERP.\nКлюч 1С: {row.ExternalId}\nИНН: {row.Inn}\nОГРН: {row.Ogrn}\nОКВЭД: {row.Okved}\nТип деятельности: {row.ActivityType}\nРегион: {row.Region}\nАдрес: {row.Address}\nТелефон: {row.Phone}\nEmail: {row.Email}";

    private static string BuildDealComment(ClientRow row) =>
        $"Импортировано из 1С ERP.\nКлиент: {row.Name}\nИНН: {row.Inn}\nОГРН: {row.Ogrn}\nОКВЭД: {row.Okved}\nТип деятельности: {row.ActivityType}\nМенеджер 1С: {row.Manager}\nПоследняя дата заказа: {FormatDate(row.LastOrderDate)}\nВыручка: {row.Revenue}\nКг: {row.Kg}\nПотенциал: {row.Potential}\nНоменклатура: {string.Join(", ", row.EffectiveProducts)}\nКонтакты: {row.Phone} {row.Email}";

    private static async Task<int> FirstIdAsync(BitrixClient client, string method, object payload)
    {
        using var doc = await client.CallAsync(method, payload);
        if (!doc.RootElement.TryGetProperty("result", out var result) || result.ValueKind != JsonValueKind.Array)
        {
            return 0;
        }

        foreach (var item in result.EnumerateArray())
        {
            if (int.TryParse(GetString(item, "ID"), out var id))
            {
                return id;
            }
        }

        return 0;
    }

    private static int GetIntResult(JsonDocument doc)
    {
        var result = doc.RootElement.GetProperty("result");
        return result.ValueKind == JsonValueKind.Number
            ? result.GetInt32()
            : int.TryParse(result.GetString(), out var id) ? id : 0;
    }

    private static void AddCustom(IDictionary<string, object?> fields, string field, object? value)
    {
        if (!string.IsNullOrWhiteSpace(field) && value is not null && !string.IsNullOrWhiteSpace(value.ToString()))
        {
            fields[field] = value;
        }
    }

    private static string GetString(JsonElement item, string property)
    {
        if (!item.TryGetProperty(property, out var value))
        {
            return "";
        }

        return value.ValueKind switch
        {
            JsonValueKind.String => value.GetString() ?? "",
            JsonValueKind.Number => value.GetRawText(),
            _ => ""
        };
    }

    private static string Normalize(string value) =>
        new(value.Trim().ToLowerInvariant().Where(ch => !char.IsWhiteSpace(ch)).ToArray());

    private static string FormatDate(string value) =>
        DateTime.TryParse(value, out var date) ? date.ToString("dd.MM.yyyy") : "";

    private static string? GetArg(string[] args, string name)
    {
        for (var i = 0; i < args.Length - 1; i++)
        {
            if (string.Equals(args[i], name, StringComparison.OrdinalIgnoreCase))
            {
                return args[i + 1];
            }
        }

        return null;
    }

    private static Dictionary<string, string> LoadEnv(string path)
    {
        var result = new Dictionary<string, string>(StringComparer.OrdinalIgnoreCase);
        if (!File.Exists(path))
        {
            return result;
        }

        foreach (var raw in File.ReadAllLines(path, Encoding.UTF8))
        {
            var line = raw.Trim();
            if (line.Length == 0 || line.StartsWith('#'))
            {
                continue;
            }

            var index = line.IndexOf('=');
            if (index <= 0)
            {
                continue;
            }

            result[line[..index].Trim()] = line[(index + 1)..].Trim().Trim('"');
        }

        return result;
    }

    private static string GetEnv(IReadOnlyDictionary<string, string> env, string key) =>
        env.TryGetValue(key, out var value) ? value : "";

    private static void PrintHelp()
    {
        Console.WriteLine("B24ClientBridge --input export.json [--webhook https://...]");
        Console.WriteLine("Если --webhook не указан, используется .env рядом с exe.");
    }
}

internal sealed class BitrixClient(string webhook)
{
    private static readonly HttpClient Http = new() { Timeout = TimeSpan.FromSeconds(120) };
    private readonly string _webhook = webhook.Trim().TrimEnd('/');

    public async Task<JsonDocument> CallAsync(string method, object payload)
    {
        using var request = new HttpRequestMessage(HttpMethod.Post, $"{_webhook}/{method}.json")
        {
            Content = new StringContent(JsonSerializer.Serialize(payload, App.JsonOptions), Encoding.UTF8, "application/json")
        };
        request.Headers.Accept.Add(new MediaTypeWithQualityHeaderValue("application/json"));

        using var response = await Http.SendAsync(request);
        var content = await response.Content.ReadAsStringAsync();
        var doc = JsonDocument.Parse(content);
        if (doc.RootElement.TryGetProperty("error", out var error))
        {
            var description = doc.RootElement.TryGetProperty("error_description", out var desc) ? desc.GetString() : "";
            throw new InvalidOperationException($"{method}: {error.GetString()}: {description}");
        }

        response.EnsureSuccessStatusCode();
        return doc;
    }
}

internal sealed class ExportPayload
{
    public List<ClientRow>? Clients { get; set; }
}

internal sealed class ExportSettings
{
    public string DealCategoryName { get; set; } = "Новые клиенты";
    public string DealStageName { get; set; } = "Лид";
    public string CompanyExternalIdField { get; set; } = "UF_CRM_COMPANY_1C_GUID";
    public string DealExternalIdField { get; set; } = "UF_CRM_DEAL_1C_GUID";
    public string DealProductsField { get; set; } = "UF_CRM_PRODUCT_GROUPS";
    public string DealPotentialField { get; set; } = "UF_CRM_POTENTIAL";
    public string DealActivityTypeField { get; set; } = "";

    public static ExportSettings FromEnv(IReadOnlyDictionary<string, string> env) => new()
    {
        DealCategoryName = Get(env, "BITRIX_DEAL_CATEGORY_NAME", "Новые клиенты"),
        DealStageName = Get(env, "BITRIX_DEAL_STAGE_NAME", "Лид"),
        CompanyExternalIdField = Get(env, "BITRIX_COMPANY_EXTERNAL_ID_FIELD", "UF_CRM_COMPANY_1C_GUID"),
        DealExternalIdField = Get(env, "BITRIX_DEAL_EXTERNAL_ID_FIELD", "UF_CRM_DEAL_1C_GUID"),
        DealProductsField = Get(env, "BITRIX_DEAL_PRODUCTS_FIELD", Get(env, "BITRIX_DEAL_PRODUCT_GROUPS_FIELD", "UF_CRM_PRODUCT_GROUPS")),
        DealPotentialField = Get(env, "BITRIX_DEAL_POTENTIAL_FIELD", "UF_CRM_POTENTIAL"),
        DealActivityTypeField = Get(env, "BITRIX_DEAL_ACTIVITY_TYPE_FIELD", "")
    };

    private static string Get(IReadOnlyDictionary<string, string> env, string key, string defaultValue) =>
        env.TryGetValue(key, out var value) && !string.IsNullOrWhiteSpace(value) ? value : defaultValue;
}

internal sealed class ClientRow
{
    public string ExternalId { get; set; } = "";
    public string Name { get; set; } = "";
    public string Inn { get; set; } = "";
    public string Ogrn { get; set; } = "";
    public string Okved { get; set; } = "";
    public string Address { get; set; } = "";
    public string Region { get; set; } = "";
    public string Manager { get; set; } = "";
    public string LastOrderDate { get; set; } = "";
    public List<string>? Products { get; set; }
    public List<string>? ProductGroups { get; set; }
    public decimal Revenue { get; set; }
    public decimal Kg { get; set; }
    public string Potential { get; set; } = "";
    public string ActivityType { get; set; } = "";
    public string Phone { get; set; } = "";
    public string Email { get; set; } = "";

    [JsonIgnore]
    public IReadOnlyList<string> EffectiveProducts => Products is { Count: > 0 } ? Products : ProductGroups ?? [];
}
