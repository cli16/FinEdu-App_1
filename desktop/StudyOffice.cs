using System.Globalization;
using System.IO;
using System.IO.Packaging;
using System.Text;
using System.Text.RegularExpressions;
using System.Xml.Linq;

namespace FinEduApp;

// Standalone Office packages, no Office installation, macros, external links or online conversion.
internal static class StudyOffice
{
    private const string Relationships = "http://schemas.openxmlformats.org/officeDocument/2006/relationships/";
    private static readonly XNamespace R = Relationships.TrimEnd('/');
    private static readonly XNamespace S = "http://schemas.openxmlformats.org/spreadsheetml/2006/main";
    private static readonly XNamespace P = "http://schemas.openxmlformats.org/presentationml/2006/main";
    private static readonly XNamespace A = "http://schemas.openxmlformats.org/drawingml/2006/main";

    private static PackagePart Part(Package package, string path, string type)
    {
        var uri = new Uri("/" + path, UriKind.Relative);
        return package.CreatePart(uri, $"application/vnd.openxmlformats-officedocument.{type}+xml", CompressionOption.Normal);
    }

    private static string Link(PackagePart source, PackagePart target, string type) =>
        source.CreateRelationship(PackUriHelper.GetRelativeUri(source.Uri, target.Uri), TargetMode.Internal, Relationships + type).Id;

    private static void Write(PackagePart part, XElement xml)
    {
        using var stream = part.GetStream(FileMode.Create, FileAccess.Write);
        xml.Save(stream, SaveOptions.DisableFormatting);
    }

    private static string Clean(string value) => CleanXmlText(value);

    /// <summary>
    /// Removes characters that are illegal in XML 1.0 (C0 controls except tab/newline/carriage
    /// return, and U+FFFE/U+FFFF) and replaces unpaired UTF-16 surrogates with U+FFFD. Valid
    /// surrogate pairs (emoji, supplementary CJK), tab, newline, carriage return and DEL
    /// (U+007F, legal in XML 1.0) are preserved unchanged.
    /// </summary>
    public static string CleanXmlText(string value)
    {
        if (string.IsNullOrEmpty(value)) return value;
        var sb = new StringBuilder(value.Length);
        for (var i = 0; i < value.Length; i++)
        {
            var c = value[i];
            if (char.IsHighSurrogate(c))
            {
                if (i + 1 < value.Length && char.IsLowSurrogate(value[i + 1]))
                {
                    sb.Append(c).Append(value[i + 1]);
                    i++;
                }
                else
                {
                    sb.Append('\uFFFD');
                }
                continue;
            }
            if (char.IsLowSurrogate(c))
            {
                sb.Append('\uFFFD');
                continue;
            }
            if ((c <= '\u001F' && c != '\t' && c != '\n' && c != '\r') || c == '\uFFFE' || c == '\uFFFF') continue;
            sb.Append(c);
        }
        return sb.ToString();
    }

    private static XElement Tree() => new(P + "spTree",
        new XElement(P + "nvGrpSpPr", new XElement(P + "cNvPr", new XAttribute("id", 1), new XAttribute("name", "")),
            new XElement(P + "cNvGrpSpPr"), new XElement(P + "nvPr")), new XElement(P + "grpSpPr"));

    private static XElement Color(string rgb) => new(A + "solidFill", new XElement(A + "srgbClr", new XAttribute("val", rgb)));

    private static XElement TextBox(int id, int top, int height, int size, string color, params string[] lines) =>
        new(P + "sp", new XElement(P + "nvSpPr",
                new XElement(P + "cNvPr", new XAttribute("id", id), new XAttribute("name", $"内容 {id}")),
                new XElement(P + "cNvSpPr", new XAttribute("txBox", 1)), new XElement(P + "nvPr")),
            new XElement(P + "spPr", new XElement(A + "xfrm",
                new XElement(A + "off", new XAttribute("x", 760000), new XAttribute("y", top)),
                new XElement(A + "ext", new XAttribute("cx", 10670000), new XAttribute("cy", height))),
                new XElement(A + "prstGeom", new XAttribute("prst", "rect"), new XElement(A + "avLst"))),
            new XElement(P + "txBody", new XElement(A + "bodyPr", new XElement(A + "normAutofit")), new XElement(A + "lstStyle"),
                lines.Select(line => new XElement(A + "p", new XElement(A + "r",
                    new XElement(A + "rPr", new XAttribute("lang", "zh-CN"), new XAttribute("sz", size),
                        new XAttribute("b", id == 3 ? 1 : 0), Color(color),
                        new XElement(A + "latin", new XAttribute("typeface", "Microsoft YaHei")),
                        new XElement(A + "ea", new XAttribute("typeface", "Microsoft YaHei"))),
                    new XElement(A + "t", line))))));

    private static XElement Theme()
    {
        string[] keys = ["dk1", "lt1", "dk2", "lt2", "accent1", "accent2", "accent3", "accent4", "accent5", "accent6", "hlink", "folHlink"];
        string[] colors = ["112F35", "FFFFFF", "21474E", "F2F8F7", "006C63", "96E6CC", "E0A852", "4781A1", "A08BC8", "AF5350", "006C63", "4781A1"];
        XElement Fonts(string kind) => new(A + kind, new[] { "latin", "ea", "cs" }
            .Select(tag => new XElement(A + tag, new XAttribute("typeface", "Microsoft YaHei"))));
        XElement Styles(string tag, XElement value) => new(A + tag, Enumerable.Repeat(value, 3));
        return new XElement(A + "theme", new XAttribute("name", "FinEdu"), new XElement(A + "themeElements",
            new XElement(A + "clrScheme", new XAttribute("name", "FinEdu"), keys.Select((k, i) =>
                new XElement(A + k, new XElement(A + "srgbClr", new XAttribute("val", colors[i]))))),
            new XElement(A + "fontScheme", new XAttribute("name", "FinEdu"), Fonts("majorFont"), Fonts("minorFont")),
            new XElement(A + "fmtScheme", new XAttribute("name", "FinEdu"),
                Styles("fillStyleLst", Color("006C63")), Styles("lnStyleLst", new XElement(A + "ln", Color("006C63"))),
                Styles("effectStyleLst", new XElement(A + "effectStyle", new XElement(A + "effectLst"))),
                Styles("bgFillStyleLst", Color("FFFFFF")))));
    }

    private static IEnumerable<string[]> Pages(string markdown)
    {
        var page = new List<string>();
        foreach (string raw in Clean(markdown).ReplaceLineEndings("\n").Split('\n'))
        {
            var line = raw.Trim().Replace("**", "").Replace("`", "");
            if (line.Length == 0 || Regex.IsMatch(line, @"^[|:\s-]+$")) continue;
            if (line.StartsWith('#'))
            {
                if (page.Count >= 5) { yield return page.ToArray(); page.Clear(); }
                line = line.TrimStart('#').Trim();
            }
            while (line.Length > 0)
            {
                int count = Math.Min(line.Length, 34);
                if (char.IsHighSurrogate(line[count - 1])) count--;
                page.Add(line[..count]);
                line = line[count..];
                if (page.Count == 9) { yield return page.ToArray(); page.Clear(); }
            }
        }
        if (page.Count > 0) yield return page.ToArray();
    }

    internal static byte[] Slides(StudyReport report)
    {
        using var file = new MemoryStream();
        using (var package = Package.Open(file, FileMode.Create, FileAccess.ReadWrite))
        {
            var deck = Part(package, "ppt/presentation.xml", "presentationml.presentation.main");
            package.CreateRelationship(deck.Uri, TargetMode.Internal, Relationships + "officeDocument");
            var master = Part(package, "ppt/slideMasters/slideMaster1.xml", "presentationml.slideMaster");
            var layout = Part(package, "ppt/slideLayouts/slideLayout1.xml", "presentationml.slideLayout");
            var theme = Part(package, "ppt/theme/theme1.xml", "theme");
            Write(theme, Theme());
            Link(master, theme, "theme");
            Link(layout, master, "slideMaster");
            Write(layout, new XElement(P + "sldLayout", new XAttribute("type", "blank"),
                new XElement(P + "cSld", Tree())));
            var mapping = new XElement(P + "clrMap", new XAttribute("bg1", "lt1"), new XAttribute("bg2", "lt2"),
                new XAttribute("tx1", "dk1"), new XAttribute("tx2", "dk2"));
            foreach (var name in new[] { "accent1", "accent2", "accent3", "accent4", "accent5", "accent6", "hlink", "folHlink" })
                mapping.Add(new XAttribute(name, name));
            Write(master, new XElement(P + "sldMaster", new XElement(P + "cSld", Tree()), mapping,
                new XElement(P + "sldLayoutIdLst", new XElement(P + "sldLayoutId", new XAttribute("id", 2147483649u),
                    new XAttribute(R + "id", Link(master, layout, "slideLayout"))))));
            var ids = new XElement(P + "sldIdLst");
            var pages = Pages(report.Markdown).DefaultIfEmpty(["暂无周报正文"]).ToArray();
            for (int i = 0; i < pages.Length; i++)
            {
                var slide = Part(package, $"ppt/slides/slide{i + 1}.xml", "presentationml.slide");
                Link(slide, layout, "slideLayout");
                ids.Add(new XElement(P + "sldId", new XAttribute("id", 256 + i), new XAttribute(R + "id", Link(deck, slide, "slide"))));
                var tree = Tree();
                tree.Add(TextBox(2, 340000, 460000, 1400, "006C63", $"FinEdu     /     学习档案                                   {report.Week}"));
                tree.Add(TextBox(3, 900000, 700000, 3100, "112F35", "学习周报"));
                tree.Add(TextBox(4, 1850000, 4150000, 2100, "21474E", pages[i]));
                tree.Add(TextBox(5, 6100000, 460000, 1300, "006C63", $"本周回顾     /     {i + 1:00}   ·   {pages.Length:00}"));
                Write(slide, new XElement(P + "sld", new XElement(P + "cSld",
                    new XElement(P + "bg", new XElement(P + "bgPr", Color("F2F8F7"))), tree)));
            }
            Write(deck, new XElement(P + "presentation",
                new XElement(P + "sldMasterIdLst", new XElement(P + "sldMasterId", new XAttribute("id", 2147483648u),
                    new XAttribute(R + "id", Link(deck, master, "slideMaster")))), ids,
                new XElement(P + "sldSz", new XAttribute("cx", 12192000), new XAttribute("cy", 6858000)),
                new XElement(P + "notesSz", new XAttribute("cx", 6858000), new XAttribute("cy", 9144000))));
        }
        return file.ToArray();
    }

    internal static byte[] Progress(StudyProgress progress)
    {
        using var file = new MemoryStream();
        using (var package = Package.Open(file, FileMode.Create, FileAccess.ReadWrite))
        {
            var book = Part(package, "xl/workbook.xml", "spreadsheetml.sheet.main");
            package.CreateRelationship(book.Uri, TargetMode.Internal, Relationships + "officeDocument");
            var sheets = new XElement(S + "sheets");
            void Sheet(int number, string name, double[] widths, IEnumerable<object?[]> values)
            {
                var sheet = Part(package, $"xl/worksheets/sheet{number}.xml", "spreadsheetml.worksheet");
                sheets.Add(new XElement(S + "sheet", new XAttribute("name", name), new XAttribute("sheetId", number),
                    new XAttribute(R + "id", Link(book, sheet, "worksheet"))));
                var rows = new XElement(S + "sheetData");
                int index = 0;
                foreach (var row in values)
                {
                    var cells = new XElement(S + "row", new XAttribute("r", ++index));
                    for (int col = 0; col < row.Length; ++col)
                    {
                        var value = row[col];
                        if (value == null) continue;
                        var cell = new XElement(S + "c", new XAttribute("r", $"{(char)('A' + col)}{index}"));
                        // Never interpret user/model text as a formula, even when it begins with '='.
                        if (value is string text)
                            cell.Add(new XAttribute("t", "inlineStr"), new XElement(S + "is", new XElement(S + "t", Clean(text))));
                        else cell.Add(new XElement(S + "v", Convert.ToString(value, CultureInfo.InvariantCulture)));
                        cells.Add(cell);
                    }
                    rows.Add(cells);
                }
                Write(sheet, new XElement(S + "worksheet",
                    new XElement(S + "sheetViews", new XElement(S + "sheetView", new XAttribute("workbookViewId", 0),
                        new XElement(S + "pane", new XAttribute("ySplit", 1), new XAttribute("topLeftCell", "A2"),
                            new XAttribute("activePane", "bottomLeft"), new XAttribute("state", "frozen")))),
                    new XElement(S + "cols", widths.Select((width, i) => new XElement(S + "col", new XAttribute("min", i + 1),
                        new XAttribute("max", i + 1), new XAttribute("width", width), new XAttribute("customWidth", 1)))),
                    rows, new XElement(S + "autoFilter", new XAttribute("ref", $"A1:{(char)('A' + widths.Length - 1)}{index}"))));
            }
            var tasks = progress.Tasks ?? [];
            Sheet(1, "任务进度", [16, 55, 14, 12], tasks.Select(t => new object?[]
                { t.Date, t.Topic, t.Status switch { "done" => "已完成", "doing" => "进行中", "skipped" => "跳过", _ => "待办" }, t.Score })
                .Prepend(["日期", "学习任务", "状态", "得分"]));
            Sheet(2, "掌握度", [45, 20], (progress.Mastery ?? []).OrderBy(kv => kv.Value)
                .Select(kv => new object?[] { kv.Key, Math.Round(kv.Value * 100, 2) }).Prepend(["知识点", "掌握度（%）"]));
            Sheet(3, "概览", [18, 16, 16, 16], [["记录周次", "连续学习天数", "任务总数", "已完成"],
                [progress.Week, progress.Streak, tasks.Count, tasks.Count(t => t.Status == "done")]]);
            Write(book, new XElement(S + "workbook", new XAttribute(XNamespace.Xmlns + "r", R), sheets));
        }
        return file.ToArray();
    }
}
