using System.IO;
using System.Text;
using System.Text.Json;

namespace FinEduApp;

/// <summary>
/// Pure text rules for smart input suggestions (no WPF dependency so StudyChecks can test them).
/// The backend already validates the suggestion; these are defensive limits on the desktop side.
/// </summary>
internal static class SuggestionText
{
    public const int MaxLength = 60;
    public const int MaxDisplayUnits = 48;
    public const string Ellipsis = "…";
    public const string KeycapLabel = "Tab 填入";
    private const string MarkdownSymbols = "`#*_[]{}<>|~\\";

    /// <summary>
    /// Returns the trimmed suggestion, or null when the raw value is not a safe single-line plain text
    /// suggestion (blank, longer than 60 chars, contains newlines/control chars, Markdown markup or
    /// broken surrogate pairs).
    /// </summary>
    public static string? Normalize(string? raw)
    {
        if (string.IsNullOrWhiteSpace(raw)) return null;
        var trimmed = raw.Trim();
        if (trimmed.Length == 0 || trimmed.Length > MaxLength) return null;
        for (var i = 0; i < trimmed.Length; i++)
        {
            var c = trimmed[i];
            if (char.IsControl(c) || c is '\u2028' or '\u2029') return null;
            if (char.IsHighSurrogate(c))
            {
                if (i + 1 >= trimmed.Length || !char.IsLowSurrogate(trimmed[i + 1])) return null;
                i++;
                continue;
            }
            if (char.IsLowSurrogate(c)) return null;
            if (MarkdownSymbols.Contains(c)) return null;
        }
        return trimmed;
    }

    /// <summary>
    /// Fits a suggestion into at most <paramref name="maxUnits"/> display units (one CJK char or
    /// surrogate pair counts as one), appending an ellipsis when truncated. The keycap lives in its
    /// own column, so this cap is the text-side budget that keeps the keycap visible.
    /// </summary>
    public static string Fit(string? text, int maxUnits = MaxDisplayUnits)
    {
        if (string.IsNullOrEmpty(text) || maxUnits <= 0) return "";
        if (CountUnits(text) <= maxUnits) return text;
        if (maxUnits == 1) return Ellipsis;
        var builder = new StringBuilder(maxUnits);
        var units = 0;
        for (var i = 0; i < text.Length && units < maxUnits - 1; i++)
        {
            var c = text[i];
            if (char.IsHighSurrogate(c) && i + 1 < text.Length && char.IsLowSurrogate(text[i + 1]))
            {
                builder.Append(c).Append(text[i + 1]);
                i++;
            }
            else builder.Append(c);
            units++;
        }
        builder.Append(Ellipsis);
        return builder.ToString();
    }

    private static int CountUnits(string text)
    {
        var count = 0;
        for (var i = 0; i < text.Length; i++)
        {
            if (char.IsHighSurrogate(text[i]) && i + 1 < text.Length && char.IsLowSurrogate(text[i + 1])) i++;
            count++;
        }
        return count;
    }
}

/// <summary>
/// Local preference for smart input suggestions, stored like StudyReminders under Backend.DataRoot:
/// %LOCALAPPDATA%\FinEduApp\suggestion-settings.json with key "Enabled" (default true).
/// </summary>
internal sealed record SuggestionSettings(bool Enabled = true)
{
    internal const string FileName = "suggestion-settings.json";
    internal static string FilePath => Path.Combine(Backend.DataRoot, FileName);

    internal static SuggestionSettings Load()
    {
        try
        {
            var path = FilePath;
            if (!File.Exists(path)) return new SuggestionSettings(true);
            using var doc = JsonDocument.Parse(File.ReadAllText(path));
            if (doc.RootElement.ValueKind == JsonValueKind.Object)
            {
                foreach (var property in doc.RootElement.EnumerateObject())
                {
                    if (!string.Equals(property.Name, nameof(Enabled), StringComparison.OrdinalIgnoreCase)) continue;
                    if (property.Value.ValueKind is JsonValueKind.True or JsonValueKind.False)
                        return new SuggestionSettings(property.Value.GetBoolean());
                }
            }
        }
        catch (Exception ex) when (ex is IOException or UnauthorizedAccessException or JsonException)
        {
            // A missing or damaged preference file falls back to the default (enabled).
        }
        return new SuggestionSettings(true);
    }

    internal void Save()
    {
        var path = FilePath;
        Directory.CreateDirectory(Path.GetDirectoryName(path)!);
        var temp = path + "." + Guid.NewGuid().ToString("N") + ".tmp";
        try
        {
            File.WriteAllText(temp, JsonSerializer.Serialize(this));
            File.Move(temp, path, true);
        }
        finally { File.Delete(temp); }
    }
}
