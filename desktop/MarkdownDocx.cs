using System.Globalization;
using System.IO;
using System.IO.Compression;
using System.Text;
using System.Text.RegularExpressions;
using System.Xml;
using Markdig.Extensions.Mathematics;
using Markdig.Extensions.Tables;
using Markdig.Extensions.TaskLists;
using Markdig.Syntax;
using Markdig.Syntax.Inlines;
using MdBlock = Markdig.Syntax.Block;
using MdTable = Markdig.Extensions.Tables.Table;
using MdTableCell = Markdig.Extensions.Tables.TableCell;
using MdTableRow = Markdig.Extensions.Tables.TableRow;

namespace FinEduApp;

/// <summary>
/// Offline DOCX writer: converts the Markdig AST to a minimal WordprocessingML package
/// (no external dependency). Formulas are converted to readable Unicode text via <see cref="LatexText"/>.
/// </summary>
internal static class MarkdownDocx
{
    private const string W = "http://schemas.openxmlformats.org/wordprocessingml/2006/main";
    private const string R = "http://schemas.openxmlformats.org/officeDocument/2006/relationships";
    private const int ContentWidthTwips = 9638; // A4 (11906) minus two 1134 twip margins

    private readonly record struct Ctx(bool Quote = false, int Indent = 0);

    public static byte[] Build(string markdown, string? title = null)
    {
        var doc = MarkdownRenderer.Parse(markdown);
        var docTitle = string.IsNullOrWhiteSpace(title) ? "FinEdu 文档" : title.Trim();
        var parts = new List<(string Name, byte[] Data)>
        {
            ("[Content_Types].xml", Utf8(ContentTypes)),
            ("_rels/.rels", Utf8(PackageRels)),
            ("docProps/core.xml", Serialize(w => WriteCore(w, docTitle))),
            ("docProps/app.xml", Utf8(AppProps)),
            ("word/_rels/document.xml.rels", Utf8(DocumentRels)),
            ("word/styles.xml", Utf8(Styles)),
            ("word/document.xml", Serialize(w => WriteDocument(w, doc))),
        };

        using var buffer = new MemoryStream();
        using (var zip = new ZipArchive(buffer, ZipArchiveMode.Create, true))
        {
            foreach (var (name, data) in parts)
            {
                var entry = zip.CreateEntry(name, CompressionLevel.Optimal);
                using var stream = entry.Open();
                stream.Write(data, 0, data.Length);
            }
        }
        return buffer.ToArray();
    }

    private static byte[] Utf8(string text) => new UTF8Encoding(false).GetBytes(text);

    private static byte[] Serialize(Action<XmlWriter> write)
    {
        using var stream = new MemoryStream();
        var settings = new XmlWriterSettings
        {
            Encoding = new UTF8Encoding(false),
            Indent = false,
            OmitXmlDeclaration = false,
            CheckCharacters = false,
            NewLineHandling = NewLineHandling.None,
        };
        using (var writer = XmlWriter.Create(stream, settings))
        {
            writer.WriteStartDocument();
            write(writer);
            writer.WriteEndDocument();
        }
        return stream.ToArray();
    }

    private static void WriteCore(XmlWriter w, string title)
    {
        const string cp = "http://schemas.openxmlformats.org/package/2006/metadata/core-properties";
        const string dc = "http://purl.org/dc/elements/1.1/";
        const string dcterms = "http://purl.org/dc/terms/";
        const string xsi = "http://www.w3.org/2001/XMLSchema-instance";
        w.WriteStartElement("cp", "coreProperties", cp);
        w.WriteAttributeString("xmlns", "dc", null, dc);
        w.WriteAttributeString("xmlns", "dcterms", null, dcterms);
        w.WriteAttributeString("xmlns", "xsi", null, xsi);
        w.WriteElementString("dc", "title", dc, title);
        w.WriteElementString("dc", "creator", dc, "FinEdu");
        w.WriteElementString("cp", "lastModifiedBy", cp, "FinEdu");
        var now = DateTime.UtcNow.ToString("yyyy-MM-ddTHH:mm:ssZ", CultureInfo.InvariantCulture);
        foreach (var element in new[] { "created", "modified" })
        {
            w.WriteStartElement("dcterms", element, dcterms);
            w.WriteAttributeString("xsi", "type", xsi, "dcterms:W3CDTF");
            w.WriteString(now);
            w.WriteEndElement();
        }
        w.WriteEndElement();
    }

    private static void WriteDocument(XmlWriter w, MarkdownDocument doc)
    {
        w.WriteStartElement("w", "document", W);
        w.WriteAttributeString("xmlns", "r", null, R);
        w.WriteStartElement("w", "body", W);
        WriteBlocks(w, doc, new Ctx());
        w.WriteStartElement("w", "sectPr", W);
        w.WriteStartElement("w", "pgSz", W);
        w.WriteAttributeString("w", "w", W, "11906");
        w.WriteAttributeString("w", "h", W, "16838");
        w.WriteEndElement();
        w.WriteStartElement("w", "pgMar", W);
        foreach (var (name, value) in new[]
                 {
                     ("top", "1134"), ("right", "1134"), ("bottom", "1134"), ("left", "1134"),
                     ("header", "708"), ("footer", "708"), ("gutter", "0"),
                 })
            w.WriteAttributeString("w", name, W, value);
        w.WriteEndElement();
        w.WriteEndElement();
        w.WriteEndElement();
        w.WriteEndElement();
    }

    private static void WriteBlocks(XmlWriter w, ContainerBlock container, Ctx ctx)
    {
        foreach (var block in container) WriteBlock(w, block, ctx);
    }

    private static void WriteBlock(XmlWriter w, MdBlock block, Ctx ctx)
    {
        switch (block)
        {
            case HeadingBlock heading:
                WriteHeading(w, heading, ctx);
                break;
            case ParagraphBlock paragraph:
                WriteParagraph(w, paragraph, ctx);
                break;
            case MathBlock math:
                WriteMathBlock(w, ExtractLines(math), ctx);
                break;
            case FencedCodeBlock fenced:
                WriteCode(w, ExtractLines(fenced), ctx);
                break;
            case CodeBlock code:
                WriteCode(w, ExtractLines(code), ctx);
                break;
            case QuoteBlock quote:
                WriteBlocks(w, quote, ctx with { Quote = true, Indent = ctx.Indent + 240 });
                break;
            case ListBlock list:
                WriteList(w, list, ctx);
                break;
            case MdTable table:
                WriteTable(w, table, ctx);
                break;
            case ThematicBreakBlock:
                WriteRule(w);
                break;
            case HtmlBlock html:
                var raw = Regex.Replace(ExtractLines(html), "<[^>]+>", "").Trim();
                if (raw.Length > 0) WritePlainParagraph(w, raw, ctx);
                break;
            case ContainerBlock container:
                WriteBlocks(w, container, ctx);
                break;
        }
    }

    private static void WriteHeading(XmlWriter w, HeadingBlock heading, Ctx ctx)
    {
        var level = Math.Clamp(heading.Level, 1, 4);
        var style = level switch { 1 => "Heading1", 2 => "Heading2", 3 => "Heading3", _ => "Heading4" };
        BeginParagraph(w, style: style, indent: ctx.Indent, quote: ctx.Quote, after: 140, line: 300);
        if (heading.Inline != null) WriteInlines(w, heading.Inline, new Fmt());
        EndParagraph(w);
    }

    private static void WriteParagraph(XmlWriter w, ParagraphBlock paragraph, Ctx ctx)
    {
        if (paragraph.Inline == null) return;
        var onlyDisplayMath = paragraph.Inline.FirstChild is MathInline { DelimiterCount: >= 2 } && paragraph.Inline.FirstChild.NextSibling == null;
        BeginParagraph(w, align: onlyDisplayMath ? "center" : null, indent: ctx.Indent,
            quote: ctx.Quote, after: 120, line: 300);
        WriteInlines(w, paragraph.Inline, new Fmt());
        EndParagraph(w);
    }

    private static void WritePlainParagraph(XmlWriter w, string text, Ctx ctx)
    {
        BeginParagraph(w, indent: ctx.Indent, quote: ctx.Quote, after: 100, line: 300);
        WriteRun(w, text, new Fmt());
        EndParagraph(w);
    }

    private static void WriteMathBlock(XmlWriter w, string latex, Ctx ctx)
    {
        var text = LatexText.ToPlain(latex);
        if (text.Length == 0) return;
        BeginParagraph(w, align: "center", indent: ctx.Indent, quote: ctx.Quote, after: 100, line: 280);
        WriteRun(w, text, new Fmt { Math = true });
        EndParagraph(w);
    }

    private static void WriteCode(XmlWriter w, string code, Ctx ctx)
    {
        BeginParagraph(w, indent: ctx.Indent + 120, quote: ctx.Quote, shade: "F5F8F8", after: 140, line: 240);
        WriteRun(w, code.TrimEnd('\n', '\r'), new Fmt { Code = true });
        EndParagraph(w);
    }

    private static void WriteRule(XmlWriter w)
    {
        w.WriteStartElement("w", "p", W);
        w.WriteStartElement("w", "pPr", W);
        w.WriteStartElement("w", "pBdr", W);
        w.WriteStartElement("w", "bottom", W);
        w.WriteAttributeString("w", "val", W, "single");
        w.WriteAttributeString("w", "sz", W, "6");
        w.WriteAttributeString("w", "space", W, "1");
        w.WriteAttributeString("w", "color", W, "B9C9CA");
        w.WriteEndElement();
        w.WriteEndElement();
        WriteSpacing(w, 120, 240);
        w.WriteEndElement();
        w.WriteEndElement();
    }

    private static void WriteList(XmlWriter w, ListBlock list, Ctx ctx)
    {
        var ordered = list.IsOrdered;
        var number = 1;
        if (ordered && int.TryParse(list.OrderedStart, out var parsed) && parsed > 0) number = parsed;
        var isTask = list.OfType<ListItemBlock>().Any(item => item.FirstOrDefault() is ParagraphBlock { Inline.FirstChild: TaskList });
        foreach (var item in list.OfType<ListItemBlock>())
        {
            var marker = ordered ? $"{number++}." : (isTask ? "" : "•");
            var first = true;
            foreach (var child in item)
            {
                switch (child)
                {
                    case ParagraphBlock p when p.Inline != null:
                        var extra = marker.Length > 0 ? 260 : 0;
                        BeginParagraph(w, indent: ctx.Indent + 420 + extra, hanging: first ? extra : 0,
                            quote: ctx.Quote, after: 60, line: 300);
                        if (first && marker.Length > 0) WriteRun(w, marker + " ", new Fmt());
                        WriteInlines(w, p.Inline, new Fmt());
                        EndParagraph(w);
                        first = false;
                        break;
                    case ListBlock nested:
                        WriteList(w, nested, ctx with { Indent = ctx.Indent + 420 });
                        first = false;
                        break;
                    default:
                        WriteBlock(w, child, ctx with { Indent = ctx.Indent + 420 });
                        first = false;
                        break;
                }
            }
        }
    }

    private static void WriteTable(XmlWriter w, MdTable table, Ctx ctx)
    {
        var rows = table.OfType<MdTableRow>().ToList();
        if (rows.Count == 0) return;
        var colCount = Math.Max(table.ColumnDefinitions.Count, rows.Select(r => r.Count).DefaultIfEmpty(0).Max());
        if (colCount == 0) return;

        var weights = new double[colCount];
        for (var c = 0; c < colCount; c++) weights[c] = 8;
        foreach (var row in rows)
        {
            for (var c = 0; c < colCount; c++)
            {
                if (c >= row.Count || row[c] is not MdTableCell cell) continue;
                var length = CellPlainText(cell).Length;
                weights[c] = Math.Max(weights[c], Math.Clamp(length, 6, 44));
            }
        }
        var total = weights.Sum();
        var widths = new int[colCount];
        var assigned = 0;
        for (var c = 0; c < colCount; c++)
        {
            widths[c] = Math.Max(900, (int)Math.Round(ContentWidthTwips * weights[c] / total));
            assigned += widths[c];
        }
        if (assigned != ContentWidthTwips && colCount > 0)
            widths[^1] = Math.Max(900, widths[^1] + (ContentWidthTwips - assigned));

        w.WriteStartElement("w", "tbl", W);
        w.WriteStartElement("w", "tblPr", W);
        w.WriteStartElement("w", "tblW", W);
        w.WriteAttributeString("w", "w", W, "5000");
        w.WriteAttributeString("w", "type", W, "pct");
        w.WriteEndElement();
        w.WriteStartElement("w", "tblBorders", W);
        foreach (var edge in new[] { "top", "left", "bottom", "right", "insideH", "insideV" })
        {
            w.WriteStartElement("w", edge, W);
            w.WriteAttributeString("w", "val", W, "single");
            w.WriteAttributeString("w", "sz", W, "4");
            w.WriteAttributeString("w", "space", W, "0");
            w.WriteAttributeString("w", "color", W, "C8D8D9");
            w.WriteEndElement();
        }
        w.WriteEndElement();
        w.WriteStartElement("w", "tblCellMar", W);
        foreach (var (edge, value) in new[] { ("top", "70"), ("left", "110"), ("bottom", "70"), ("right", "110") })
        {
            w.WriteStartElement("w", edge, W);
            w.WriteAttributeString("w", "w", W, value);
            w.WriteAttributeString("w", "type", W, "dxa");
            w.WriteEndElement();
        }
        w.WriteEndElement();
        w.WriteEndElement(); // tblPr

        w.WriteStartElement("w", "tblGrid", W);
        foreach (var width in widths)
        {
            w.WriteStartElement("w", "gridCol", W);
            w.WriteAttributeString("w", "w", W, width.ToString(CultureInfo.InvariantCulture));
            w.WriteEndElement();
        }
        w.WriteEndElement();

        for (var r = 0; r < rows.Count; r++)
        {
            var row = rows[r];
            var isHeader = row.IsHeader;
            w.WriteStartElement("w", "tr", W);
            if (isHeader)
            {
                w.WriteStartElement("w", "trPr", W);
                w.WriteStartElement("w", "tblHeader", W);
                w.WriteEndElement();
                w.WriteEndElement();
            }
            for (var c = 0; c < colCount; c++)
            {
                var align = c < table.ColumnDefinitions.Count
                    ? table.ColumnDefinitions[c].Alignment switch
                    {
                        TableColumnAlign.Center => "center",
                        TableColumnAlign.Right => "right",
                        _ => "left",
                    }
                    : "left";
                w.WriteStartElement("w", "tc", W);
                w.WriteStartElement("w", "tcPr", W);
                w.WriteStartElement("w", "tcW", W);
                w.WriteAttributeString("w", "w", W, widths[c].ToString(CultureInfo.InvariantCulture));
                w.WriteAttributeString("w", "type", W, "dxa");
                w.WriteEndElement();
                if (isHeader)
                {
                    w.WriteStartElement("w", "shd", W);
                    w.WriteAttributeString("w", "val", W, "clear");
                    w.WriteAttributeString("w", "color", W, "auto");
                    w.WriteAttributeString("w", "fill", W, "EDF5F4");
                    w.WriteEndElement();
                }
                w.WriteStartElement("w", "vAlign", W);
                w.WriteAttributeString("w", "val", W, "center");
                w.WriteEndElement();
                w.WriteEndElement(); // tcPr

                var wrote = false;
                if (c < row.Count && row[c] is MdTableCell cell)
                {
                    foreach (var child in cell)
                    {
                        if (child is ParagraphBlock cp && cp.Inline != null)
                        {
                            var fmt = new Fmt { Bold = isHeader };
                            BeginParagraph(w, align: align, after: 40, line: 260);
                            WriteInlines(w, cp.Inline, fmt);
                            EndParagraph(w);
                            wrote = true;
                        }
                        else if (child is MathBlock mb)
                        {
                            var text = LatexText.ToPlain(ExtractLines(mb));
                            if (text.Length > 0)
                            {
                                BeginParagraph(w, align: "center", after: 40, line: 260);
                                WriteRun(w, text, new Fmt { Math = true });
                                EndParagraph(w);
                                wrote = true;
                            }
                        }
                        else
                        {
                            WriteBlock(w, child, new Ctx());
                            wrote = true;
                        }
                    }
                }
                if (!wrote)
                {
                    BeginParagraph(w, align: align, after: 40, line: 260);
                    EndParagraph(w);
                }
                w.WriteEndElement(); // tc
            }
            w.WriteEndElement(); // tr
        }
        w.WriteEndElement(); // tbl

        // Word requires a paragraph between a table and the following block/table end.
        BeginParagraph(w, after: 60, line: 240);
        EndParagraph(w);
    }

    private static string CellPlainText(MdTableCell cell)
    {
        var sb = new StringBuilder();
        foreach (var block in cell)
        {
            if (block is ParagraphBlock p && p.Inline != null) AppendPlainText(sb, p.Inline);
            else if (block is LeafBlock leaf && leaf.Inline != null) AppendPlainText(sb, leaf.Inline);
        }
        return sb.ToString().Trim();
    }

    private static void AppendPlainText(StringBuilder sb, ContainerInline container)
    {
        foreach (var child in container)
        {
            switch (child)
            {
                case LiteralInline lit: sb.Append(lit.Content.ToString()); break;
                case CodeInline code: sb.Append(code.Content); break;
                case MathInline math: sb.Append(LatexText.ToPlain(math.Content.ToString())); break;
                case LineBreakInline: sb.Append(' '); break;
                case ContainerInline nested: AppendPlainText(sb, nested); break;
            }
        }
    }

    private static void BeginParagraph(XmlWriter w, string? style = null, string? align = null,
        int indent = 0, int hanging = 0, bool quote = false, string? shade = null, int after = 120, int line = 300)
    {
        w.WriteStartElement("w", "p", W);
        w.WriteStartElement("w", "pPr", W);
        if (style != null)
        {
            w.WriteStartElement("w", "pStyle", W);
            w.WriteAttributeString("w", "val", W, style);
            w.WriteEndElement();
        }
        if (quote)
        {
            w.WriteStartElement("w", "pBdr", W);
            w.WriteStartElement("w", "left", W);
            w.WriteAttributeString("w", "val", W, "single");
            w.WriteAttributeString("w", "sz", W, "18");
            w.WriteAttributeString("w", "space", W, "10");
            w.WriteAttributeString("w", "color", W, "9DB4B6");
            w.WriteEndElement();
            w.WriteEndElement();
        }
        if (shade != null)
        {
            w.WriteStartElement("w", "shd", W);
            w.WriteAttributeString("w", "val", W, "clear");
            w.WriteAttributeString("w", "color", W, "auto");
            w.WriteAttributeString("w", "fill", W, shade);
            w.WriteEndElement();
        }
        WriteSpacing(w, after, line);
        if (indent > 0 || hanging > 0)
        {
            w.WriteStartElement("w", "ind", W);
            if (indent > 0) w.WriteAttributeString("w", "left", W, indent.ToString(CultureInfo.InvariantCulture));
            if (hanging > 0) w.WriteAttributeString("w", "hanging", W, hanging.ToString(CultureInfo.InvariantCulture));
            w.WriteEndElement();
        }
        if (align != null)
        {
            w.WriteStartElement("w", "jc", W);
            w.WriteAttributeString("w", "val", W, align);
            w.WriteEndElement();
        }
        w.WriteEndElement(); // pPr
    }

    private static void WriteSpacing(XmlWriter w, int after, int line)
    {
        w.WriteStartElement("w", "spacing", W);
        w.WriteAttributeString("w", "after", W, after.ToString(CultureInfo.InvariantCulture));
        w.WriteAttributeString("w", "line", W, line.ToString(CultureInfo.InvariantCulture));
        w.WriteAttributeString("w", "lineRule", W, "auto");
        w.WriteEndElement();
    }

    private static void EndParagraph(XmlWriter w) => w.WriteEndElement();

    private readonly struct Fmt
    {
        public bool Bold { get; init; }
        public bool Italic { get; init; }
        public bool Strike { get; init; }
        public bool Code { get; init; }
        public bool Underline { get; init; }
        public bool Math { get; init; }
    }

    private static void WriteInlines(XmlWriter w, ContainerInline? container, Fmt fmt)
    {
        if (container == null) return;
        foreach (var child in container)
        {
            switch (child)
            {
                case LiteralInline literal:
                    WriteRun(w, literal.Content.ToString(), fmt);
                    break;
                case EmphasisInline emphasis:
                    var nested = fmt;
                    if (emphasis.DelimiterChar == '~' && emphasis.DelimiterCount >= 2)
                        nested = new Fmt { Bold = fmt.Bold, Italic = fmt.Italic, Strike = true, Code = fmt.Code, Underline = fmt.Underline, Math = fmt.Math };
                    else if (emphasis.DelimiterCount >= 3)
                        nested = new Fmt { Bold = true, Italic = true, Strike = fmt.Strike, Code = fmt.Code, Underline = fmt.Underline, Math = fmt.Math };
                    else if (emphasis.DelimiterCount == 2)
                        nested = new Fmt { Bold = true, Italic = fmt.Italic, Strike = fmt.Strike, Code = fmt.Code, Underline = fmt.Underline, Math = fmt.Math };
                    else
                        nested = new Fmt { Bold = fmt.Bold, Italic = true, Strike = fmt.Strike, Code = fmt.Code, Underline = fmt.Underline, Math = fmt.Math };
                    WriteInlines(w, emphasis, nested);
                    break;
                case CodeInline code:
                    WriteRun(w, code.Content, new Fmt { Bold = fmt.Bold, Italic = fmt.Italic, Strike = fmt.Strike, Underline = fmt.Underline, Code = true });
                    break;
                case MathInline math:
                    var text = LatexText.ToPlain(math.Content.ToString());
                    if (math.DelimiterCount >= 2) text = "  " + text + "  ";
                    WriteRun(w, text, new Fmt { Bold = fmt.Bold, Italic = fmt.Italic, Code = false, Math = true });
                    break;
                case LineBreakInline:
                    w.WriteStartElement("w", "r", W);
                    w.WriteStartElement("w", "br", W);
                    w.WriteEndElement();
                    w.WriteEndElement();
                    break;
                case TaskList task:
                    WriteRun(w, task.Checked ? "☑ " : "☐ ", fmt);
                    break;
                case LinkInline link:
                    if (link.IsImage)
                    {
                        var alt = link.FirstChild is LiteralInline altLiteral ? altLiteral.Content.ToString() : "";
                        WriteRun(w, "[图片：" + alt + "]", fmt);
                    }
                    else
                    {
                        WriteInlines(w, link, new Fmt { Bold = fmt.Bold, Italic = fmt.Italic, Strike = fmt.Strike, Code = fmt.Code, Underline = true, Math = fmt.Math });
                    }
                    break;
                case AutolinkInline autolink:
                    WriteRun(w, autolink.Url, new Fmt { Bold = fmt.Bold, Italic = fmt.Italic, Underline = true, Code = fmt.Code });
                    break;
                case HtmlEntityInline entity:
                    WriteRun(w, entity.Transcoded.ToString(), fmt);
                    break;
                case HtmlInline:
                    break;
                case ContainerInline nestedContainer:
                    WriteInlines(w, nestedContainer, fmt);
                    break;
            }
        }
    }

    private static void WriteRun(XmlWriter w, string text, Fmt fmt)
    {
        if (string.IsNullOrEmpty(text)) return;
        var normalized = text.Replace("\r\n", "\n").Replace('\r', '\n');
        var pieces = normalized.Split('\n');
        w.WriteStartElement("w", "r", W);
        w.WriteStartElement("w", "rPr", W);
        if (fmt.Code)
        {
            w.WriteStartElement("w", "rStyle", W);
            w.WriteAttributeString("w", "val", W, "InlineCode");
            w.WriteEndElement();
            w.WriteStartElement("w", "rFonts", W);
            w.WriteAttributeString("w", "ascii", W, "Consolas");
            w.WriteAttributeString("w", "hAnsi", W, "Consolas");
            w.WriteAttributeString("w", "eastAsia", W, "Microsoft YaHei");
            w.WriteEndElement();
        }
        else if (fmt.Math)
        {
            w.WriteStartElement("w", "rFonts", W);
            w.WriteAttributeString("w", "ascii", W, "Cambria Math");
            w.WriteAttributeString("w", "hAnsi", W, "Cambria Math");
            w.WriteAttributeString("w", "eastAsia", W, "Microsoft YaHei");
            w.WriteEndElement();
        }
        if (fmt.Bold) WriteEmpty(w, "b");
        if (fmt.Italic) WriteEmpty(w, "i");
        if (fmt.Strike) WriteEmpty(w, "strike");
        if (fmt.Code)
        {
            w.WriteStartElement("w", "color", W);
            w.WriteAttributeString("w", "val", W, "0D4F49");
            w.WriteEndElement();
        }
        if (fmt.Underline)
        {
            w.WriteStartElement("w", "u", W);
            w.WriteAttributeString("w", "val", W, "single");
            w.WriteEndElement();
        }
        if (fmt.Code)
        {
            w.WriteStartElement("w", "shd", W);
            w.WriteAttributeString("w", "val", W, "clear");
            w.WriteAttributeString("w", "color", W, "auto");
            w.WriteAttributeString("w", "fill", W, "EEF4F4");
            w.WriteEndElement();
        }
        w.WriteEndElement(); // rPr
        for (var i = 0; i < pieces.Length; i++)
        {
            if (i > 0) WriteEmpty(w, "br");
            if (pieces[i].Length == 0) continue;
            w.WriteStartElement("w", "t", W);
            w.WriteAttributeString("xml", "space", "http://www.w3.org/XML/1998/namespace", "preserve");
            w.WriteString(pieces[i]);
            w.WriteEndElement();
        }
        w.WriteEndElement(); // r
    }

    private static void WriteEmpty(XmlWriter w, string local)
    {
        w.WriteStartElement("w", local, W);
        w.WriteEndElement();
    }

    private static string ExtractLines(LeafBlock leaf)
    {
        var sb = new StringBuilder();
        var lines = leaf.Lines;
        for (var i = 0; i < lines.Count; i++)
        {
            if (i > 0) sb.Append('\n');
            sb.Append(lines.Lines[i].Slice.ToString());
        }
        return sb.ToString();
    }

    private const string ContentTypes = """
<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types"><Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/><Default Extension="xml" ContentType="application/xml"/><Override PartName="/word/document.xml" ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.document.main+xml"/><Override PartName="/word/styles.xml" ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.styles+xml"/><Override PartName="/docProps/core.xml" ContentType="application/vnd.openxmlformats-package.core-properties+xml"/><Override PartName="/docProps/app.xml" ContentType="application/vnd.openxmlformats-officedocument.extended-properties+xml"/></Types>
""";

    private const string PackageRels = """
<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships"><Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" Target="word/document.xml"/><Relationship Id="rId2" Type="http://schemas.openxmlformats.org/package/2006/relationships/metadata/core-properties" Target="docProps/core.xml"/><Relationship Id="rId3" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/extended-properties" Target="docProps/app.xml"/></Relationships>
""";

    private const string DocumentRels = """
<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships"><Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/styles" Target="styles.xml"/></Relationships>
""";

    private const string AppProps = """
<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<Properties xmlns="http://schemas.openxmlformats.org/officeDocument/2006/extended-properties" xmlns:vt="http://schemas.openxmlformats.org/officeDocument/2006/docPropsVTypes"><Application>FinEdu</Application></Properties>
""";

    private const string Styles = """
<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<w:styles xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main"><w:docDefaults><w:rPrDefault><w:rPr><w:rFonts w:ascii="Calibri" w:hAnsi="Calibri" w:eastAsia="Microsoft YaHei" w:cs="Calibri"/><w:color w:val="172F39"/><w:sz w:val="21"/><w:szCs w:val="21"/><w:lang w:val="en-US" w:eastAsia="zh-CN"/></w:rPr></w:rPrDefault><w:pPrDefault><w:pPr><w:spacing w:after="120" w:line="300" w:lineRule="auto"/></w:pPr></w:pPrDefault></w:docDefaults><w:style w:type="paragraph" w:default="1" w:styleId="Normal"><w:name w:val="Normal"/><w:qFormat/></w:style><w:style w:type="paragraph" w:styleId="Heading1"><w:name w:val="heading 1"/><w:basedOn w:val="Normal"/><w:next w:val="Normal"/><w:qFormat/><w:pPr><w:keepNext/><w:spacing w:before="240" w:after="140"/></w:pPr><w:rPr><w:b/><w:color w:val="172F39"/><w:sz w:val="32"/><w:szCs w:val="32"/></w:rPr></w:style><w:style w:type="paragraph" w:styleId="Heading2"><w:name w:val="heading 2"/><w:basedOn w:val="Normal"/><w:next w:val="Normal"/><w:qFormat/><w:pPr><w:keepNext/><w:spacing w:before="220" w:after="120"/></w:pPr><w:rPr><w:b/><w:color w:val="172F39"/><w:sz w:val="28"/><w:szCs w:val="28"/></w:rPr></w:style><w:style w:type="paragraph" w:styleId="Heading3"><w:name w:val="heading 3"/><w:basedOn w:val="Normal"/><w:next w:val="Normal"/><w:qFormat/><w:pPr><w:keepNext/><w:spacing w:before="180" w:after="100"/></w:pPr><w:rPr><w:b/><w:color w:val="172F39"/><w:sz w:val="24"/><w:szCs w:val="24"/></w:rPr></w:style><w:style w:type="paragraph" w:styleId="Heading4"><w:name w:val="heading 4"/><w:basedOn w:val="Normal"/><w:next w:val="Normal"/><w:qFormat/><w:pPr><w:keepNext/><w:spacing w:before="160" w:after="80"/></w:pPr><w:rPr><w:b/><w:color w:val="172F39"/><w:sz w:val="22"/><w:szCs w:val="22"/></w:rPr></w:style><w:style w:type="character" w:styleId="InlineCode"><w:name w:val="Inline Code"/><w:rPr><w:rFonts w:ascii="Consolas" w:hAnsi="Consolas" w:eastAsia="Microsoft YaHei"/><w:color w:val="0D4F49"/><w:sz w:val="19"/><w:szCs w:val="19"/><w:shd w:val="clear" w:color="auto" w:fill="EEF4F4"/></w:rPr></w:style></w:styles>
""";
}
