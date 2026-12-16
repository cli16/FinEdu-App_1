# 第三方声明

FinEdu 使用以下第三方作品。感谢原作者的开源分享。

思考档位滑块为项目自有 WPF 自绘设计，仅风格参考 Codex，不参考或移植其他开源项目，不包含外部代码、图片或素材。

## Markdig

- 项目：<https://github.com/xoofx/markdig>
- 版本：`1.5.0`（NuGet 包引用，见 `desktop\FinEduApp.csproj`）
- 许可：BSD-2-Clause License
- 使用范围：在 `desktop\MarkdownRenderer.cs` 中解析 CommonMark / GFM（表格、任务列表、删除线、自动链接）与数学公式扩展语法。

## WpfMath / XamlMath.Shared

- 项目：<https://github.com/ForNeVeR/wpf-math>
- 版本：`2.1.0`（NuGet 包引用，见 `desktop\FinEduApp.csproj`）
- 许可：MIT License；其内嵌的 Computer Modern 数学字体采用 SIL Open Font License 1.1（OFL-1.1）
- 使用范围：在 `desktop\LatexRenderer.cs` 中离线将 LaTeX 数学公式渲染为 WPF 矢量图形。
