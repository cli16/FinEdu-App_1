using System.IO;
using DocumentFormat.OpenXml.Packaging;
using DocumentFormat.OpenXml.Validation;
using FinEduApp;

static void Check(bool ok, string label)
{
    if (!ok) throw new InvalidOperationException(label);
}

static void Validate(OpenXmlPackage package)
{
    var errors = new OpenXmlValidator().Validate(package).Take(8).ToArray();
    Check(errors.Length == 0, string.Join("\n", errors.Select(e => $"{e.Path?.XPath}: {e.Description}")));
}

var sunday = new DateOnly(2027, 1, 3);
var state = new StudyReminders(true, sunday.AddDays(-1), sunday.AddDays(-7));
var evening = sunday.ToDateTime(new TimeOnly(20, 0));
Check(state.Due(evening.AddSeconds(-1)) == default, "early delivery");
Check(state.Due(evening) == (sunday, sunday), "Sunday double delivery");
Check(state.Due(evening.AddHours(13)) == (sunday, sunday), "catch up");
Check((state with { Enabled = false }).Due(evening) == default, "disabled");
Check((state with { WeeklyRead = sunday, DailyRead = sunday }).Due(evening) == default, "duplicate");
Check(StudyReminders.Week(sunday) == "2026-W53", "ISO week year");
var actualLocal = Environment.GetEnvironmentVariable("LOCALAPPDATA");
var isolated = Directory.CreateTempSubdirectory("FinEdu-reminder-");
try
{
    Environment.SetEnvironmentVariable("LOCALAPPDATA", isolated.FullName);
    var first = StudyReminders.Load(evening.AddMinutes(-1));
    Check(first.Due(evening.AddMinutes(-1)) == default, "no initial backlog");
    var restarted = StudyReminders.Load(evening.AddHours(13));
    Check(restarted.Due(evening.AddHours(13)) == (sunday, sunday), "restart after missed reminder");
    (restarted with { DailyRead = sunday, WeeklyRead = sunday }).Save();
    Check(StudyReminders.Load(evening).Due(evening) == default, "read state persisted");
    (restarted with { Enabled = false }).Save();
    Check(!StudyReminders.Load(evening).Enabled, "preference persisted");
}
finally
{
    Environment.SetEnvironmentVariable("LOCALAPPDATA", actualLocal);
    File.Delete(Path.Combine(isolated.FullName, "FinEduApp", "student-reminders.json"));
    Directory.Delete(Path.Combine(isolated.FullName, "FinEduApp"));
    isolated.Delete();
}
var progress = new StudyProgress("2026-W53", 5, [new("2026-12-31", "=1+1", "done", 85.5),
    new("2027-01-04", "下周任务", "todo", null)], new() { ["图形"] = .73 });
var archive = new StudyArchiveSnapshot(new("", "", ""), "", "", progress,
    [new("001", "2026-12-31", "图形", "题干", "作答", "不显示答案", "失误", 1, "2027-01-03")], [], "");
Check(StudyReminders.Weekly(archive, sunday).Contains("1 / 1"), "week filter");
Check(!StudyReminders.Review(archive, sunday.AddDays(-1)).Contains("题干"), "future mistake");
var review = StudyReminders.Review(archive, sunday);
Check(review.Contains("题干") && !review.Contains("不显示答案"), "active recall");
var report = new StudyReport("2026-W53", "# 总结\n\n" + new string('学', 1800) + "结尾");
archive.Reports.Add(report);
Check(StudyReminders.Weekly(archive, sunday) == report.Markdown, "published weekly report");
using (var deck = PresentationDocument.Open(new MemoryStream(StudyOffice.Slides(report)), false))
{
    Validate(deck);
    var pages = deck.PresentationPart!.SlideParts.ToArray();
    Check(pages.Length > 1 && pages.Any(p => p.Slide.InnerText.Contains("结尾")), "pagination");
}
using (var book = SpreadsheetDocument.Open(new MemoryStream(StudyOffice.Progress(progress)), false))
{
    Validate(book);
    var sheets = book.WorkbookPart!.WorksheetParts.ToArray();
    Check(sheets.Length == 3 && sheets.Any(p => p.Worksheet.InnerText.Contains("=1+1")), "workbook data");
    Check(!sheets.Any(p => p.Worksheet.Descendants<DocumentFormat.OpenXml.Spreadsheet.CellFormula>().Any()), "formula");
}
if (args.Length == 1)
{
    using var slides = PresentationDocument.Open(Path.Combine(args[0], "2026-W51.pptx"), false);
    using var workbook = SpreadsheetDocument.Open(Path.Combine(args[0], "progress.xlsx"), false);
    Validate(slides);
    Validate(workbook);
    Check(slides.PresentationPart!.SlideParts.Any(s => s.Slide.InnerText.Contains("下周建议")), "fixture slides");
    Check(workbook.WorkbookPart!.WorksheetParts.Any(s => s.Worksheet.InnerText.Contains("分配律专项练习")), "fixture workbook");
}
Console.WriteLine("Study reminder and Open XML checks passed.");
await SharingChecks.Run();
