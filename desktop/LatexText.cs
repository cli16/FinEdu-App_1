using System.Text;
using System.Text.RegularExpressions;

namespace FinEduApp;

/// <summary>
/// Converts common LaTeX math into readable plain Unicode text. Used as the DOCX fallback
/// when <see cref="LatexOmml"/> cannot build an Office Math object; the in-app viewer and
/// PNG delivery still render real formulas via WpfMath.
/// </summary>
internal static class LatexText
{
    private static readonly Dictionary<string, string> Symbols = new(StringComparer.Ordinal)
    {
        ["times"] = "×", ["cdot"] = "·", ["div"] = "÷", ["pm"] = "±", ["mp"] = "∓",
        ["le"] = "≤", ["leq"] = "≤", ["ge"] = "≥", ["geq"] = "≥", ["ne"] = "≠", ["neq"] = "≠",
        ["lt"] = "<", ["gt"] = ">", ["approx"] = "≈", ["equiv"] = "≡", ["sim"] = "∼", ["simeq"] = "≃", ["cong"] = "≅",
        ["propto"] = "∝", ["infty"] = "∞", ["angle"] = "∠", ["triangle"] = "△", ["perp"] = "⊥", ["parallel"] = "∥",
        ["because"] = "∵", ["therefore"] = "∴", ["in"] = "∈", ["notin"] = "∉", ["ni"] = "∋",
        ["subset"] = "⊂", ["subseteq"] = "⊆", ["supset"] = "⊃", ["supseteq"] = "⊇", ["cup"] = "∪", ["cap"] = "∩",
        ["emptyset"] = "∅", ["varnothing"] = "∅", ["forall"] = "∀", ["exists"] = "∃", ["neg"] = "¬", ["land"] = "∧", ["lor"] = "∨",
        ["to"] = "→", ["rightarrow"] = "→", ["leftarrow"] = "←", ["gets"] = "←", ["leftrightarrow"] = "↔",
        ["Rightarrow"] = "⇒", ["Leftarrow"] = "⇐", ["Leftrightarrow"] = "⇔", ["implies"] = "⇒", ["iff"] = "⇔",
        ["uparrow"] = "↑", ["downarrow"] = "↓", ["mapsto"] = "↦",
        ["sum"] = "∑", ["prod"] = "∏", ["int"] = "∫", ["oint"] = "∮", ["partial"] = "∂", ["nabla"] = "∇",
        ["dots"] = "…", ["ldots"] = "…", ["cdots"] = "…", ["vdots"] = "⋮", ["ddots"] = "⋱",
        ["circ"] = "∘", ["degree"] = "°", ["prime"] = "′", ["star"] = "⋆", ["bullet"] = "•",
        ["oplus"] = "⊕", ["otimes"] = "⊗", ["mid"] = "|", ["vert"] = "|", ["Vert"] = "‖", ["lvert"] = "|", ["rvert"] = "|",
        ["alpha"] = "α", ["beta"] = "β", ["gamma"] = "γ", ["delta"] = "δ", ["epsilon"] = "ε", ["varepsilon"] = "ε",
        ["zeta"] = "ζ", ["eta"] = "η", ["theta"] = "θ", ["vartheta"] = "ϑ", ["iota"] = "ι", ["kappa"] = "κ",
        ["lambda"] = "λ", ["mu"] = "μ", ["nu"] = "ν", ["xi"] = "ξ", ["omicron"] = "ο", ["pi"] = "π", ["varpi"] = "ϖ",
        ["rho"] = "ρ", ["varrho"] = "ϱ", ["sigma"] = "σ", ["varsigma"] = "ς", ["tau"] = "τ", ["upsilon"] = "υ",
        ["phi"] = "φ", ["varphi"] = "φ", ["chi"] = "χ", ["psi"] = "ψ", ["omega"] = "ω",
        ["Gamma"] = "Γ", ["Delta"] = "Δ", ["Theta"] = "Θ", ["Lambda"] = "Λ", ["Xi"] = "Ξ", ["Pi"] = "Π",
        ["Sigma"] = "Σ", ["Upsilon"] = "Υ", ["Phi"] = "Φ", ["Psi"] = "Ψ", ["Omega"] = "Ω",
        ["sin"] = "sin", ["cos"] = "cos", ["tan"] = "tan", ["cot"] = "cot", ["sec"] = "sec", ["csc"] = "csc",
        ["arcsin"] = "arcsin", ["arccos"] = "arccos", ["arctan"] = "arctan",
        ["sinh"] = "sinh", ["cosh"] = "cosh", ["tanh"] = "tanh",
        ["log"] = "log", ["ln"] = "ln", ["lg"] = "lg", ["exp"] = "exp",
        ["lim"] = "lim", ["max"] = "max", ["min"] = "min", ["sup"] = "sup", ["inf"] = "inf",
        ["det"] = "det", ["gcd"] = "gcd", ["mod"] = "mod", ["bmod"] = "mod", ["deg"] = "degree",
        ["quad"] = " ", ["qquad"] = "  ",
        ["displaystyle"] = "", ["textstyle"] = "", ["scriptstyle"] = "", ["scriptscriptstyle"] = "",
        ["limits"] = "", ["nolimits"] = "", ["big"] = "", ["Big"] = "", ["bigg"] = "", ["Bigg"] = "",
        ["bigl"] = "", ["bigr"] = "", ["Bigl"] = "", ["Bigr"] = "", ["biggl"] = "", ["biggr"] = "",
        ["nonumber"] = "", ["notag"] = "", ["hline"] = "", ["hfill"] = "", ["allowbreak"] = "",
        ["mathstrut"] = "", ["strut"] = "", ["phantom"] = "", ["vphantom"] = "", ["hphantom"] = "",
    };

    private static readonly HashSet<string> TextCommands = new(StringComparer.Ordinal)
    {
        "text", "textrm", "textnormal", "textbf", "textit", "textsf", "texttt", "mbox", "hbox",
        "mathrm", "mathbf", "mathit", "mathsf", "mathtt", "mathcal", "mathbb", "mathfrak", "boldsymbol", "bm",
        "operatorname", "textcircled", "fbox", "boxed",
    };

    private static readonly HashSet<string> KeepArgCommands = new(StringComparer.Ordinal)
    {
        "overline", "underline", "vec", "overrightarrow", "overleftarrow", "bar", "hat", "widehat",
        "dot", "ddot", "tilde", "widetilde", "overbrace", "underbrace", "cancel", "sqrt",
    };

    private static readonly HashSet<string> MatrixEnvironments = new(StringComparer.Ordinal)
    {
        "matrix", "pmatrix", "bmatrix", "Bmatrix", "vmatrix", "Vmatrix", "smallmatrix", "array",
    };

    private static readonly HashSet<string> RowsEnvironments = new(StringComparer.Ordinal)
    {
        "cases", "aligned", "align", "align*", "alignat", "alignat*", "split", "gathered", "gather", "gather*", "array",
    };

    private static readonly Dictionary<char, char> Superscripts = new()
    {
        ['0'] = '⁰', ['1'] = '¹', ['2'] = '²', ['3'] = '³', ['4'] = '⁴', ['5'] = '⁵', ['6'] = '⁶', ['7'] = '⁷', ['8'] = '⁸', ['9'] = '⁹',
        ['+'] = '⁺', ['-'] = '⁻', ['='] = '⁼', ['('] = '⁽', [')'] = '⁾',
        ['n'] = 'ⁿ', ['i'] = 'ⁱ', ['x'] = 'ˣ', ['a'] = 'ᵃ', ['b'] = 'ᵇ', ['c'] = 'ᶜ', ['d'] = 'ᵈ', ['e'] = 'ᵉ', ['k'] = 'ᵏ',
        ['m'] = 'ᵐ', ['o'] = 'ᵒ', ['p'] = 'ᵖ', ['t'] = 'ᵗ', ['u'] = 'ᵘ', ['v'] = 'ᵛ', ['w'] = 'ʷ', ['y'] = 'ʸ', ['z'] = 'ᶻ',
    };

    private static readonly Dictionary<char, char> Subscripts = new()
    {
        ['0'] = '₀', ['1'] = '₁', ['2'] = '₂', ['3'] = '₃', ['4'] = '₄', ['5'] = '₅', ['6'] = '₆', ['7'] = '₇', ['8'] = '₈', ['9'] = '₉',
        ['+'] = '₊', ['-'] = '₋', ['='] = '₌', ['('] = '₍', [')'] = '₎',
        ['a'] = 'ₐ', ['e'] = 'ₑ', ['h'] = 'ₕ', ['i'] = 'ᵢ', ['j'] = 'ⱼ', ['k'] = 'ₖ', ['l'] = 'ₗ', ['m'] = 'ₘ', ['n'] = 'ₙ',
        ['o'] = 'ₒ', ['p'] = 'ₚ', ['r'] = 'ᵣ', ['s'] = 'ₛ', ['t'] = 'ₜ', ['u'] = 'ᵤ', ['v'] = 'ᵥ', ['x'] = 'ₓ',
    };

    private static readonly Regex Spaces = new(@"[ \t\u00A0]+", RegexOptions.Compiled);
    private static readonly Regex Newlines = new(@"\s*\n\s*", RegexOptions.Compiled);

    public static string ToPlain(string? latex)
    {
        if (string.IsNullOrWhiteSpace(latex)) return "";
        var source = latex.Trim();
        if (source.Length >= 2 && source[0] == '$' && source[^1] == '$')
            source = source.Trim('$');
        else if (source.Length >= 2 && source[0] == '$' && source.IndexOf('$', 1) < 0)
            source = source[1..];
        try
        {
            var parser = new Parser(source);
            var result = parser.Run();
            result = Newlines.Replace(result, " ");
            result = Spaces.Replace(result, " ").Trim();
            return result;
        }
        catch
        {
            return source;
        }
    }

    private sealed class Parser
    {
        private readonly string _s;
        private readonly StringBuilder _out = new();
        private readonly List<string> _envs = new();
        private int _i;

        public Parser(string source) => _s = source;

        public string Run()
        {
            while (_i < _s.Length)
            {
                var c = _s[_i];
                if (c == '\\') ParseCommand();
                else if (c == '{') { _i++; ParseGroup('}'); }
                else if (c == '}') { _i++; return _out.ToString(); }
                else if (c == '^' || c == '_') { _i++; var arg = ReadArg(); AppendScript(c, arg); }
                else if (c == '&')
                {
                    _i++;
                    _out.Append(IsMatrixEnv() ? ", " : (IsRowsEnv() ? " " : " "));
                }
                else if (c == '~') { _i++; _out.Append(' '); }
                else if (c == '$') { _i++; }
                else { _out.Append(c); _i++; }
            }
            return _out.ToString();
        }

        private void ParseGroup(char close)
        {
            while (_i < _s.Length)
            {
                var c = _s[_i];
                if (c == close) { _i++; return; }
                if (c == '\\') ParseCommand();
                else if (c == '{') { _i++; ParseGroup('}'); }
                else if (c == '^' || c == '_') { _i++; var arg = ReadArg(); AppendScript(c, arg); }
                else if (c == '&') { _i++; _out.Append(' '); }
                else if (c == '~') { _i++; _out.Append(' '); }
                else if (c == '$') { _i++; }
                else { _out.Append(c); _i++; }
            }
        }

        private bool IsMatrixEnv() => _envs.Count > 0 && MatrixEnvironments.Contains(_envs[^1]);
        private bool IsRowsEnv() => _envs.Count > 0 && RowsEnvironments.Contains(_envs[^1]);

        private void AppendScript(char kind, string arg)
        {
            if (arg.Length == 0) return;
            var map = kind == '^' ? Superscripts : Subscripts;
            var all = true;
            var sb = new StringBuilder();
            foreach (var ch in arg)
            {
                if (map.TryGetValue(ch, out var mapped)) sb.Append(mapped);
                else { all = false; break; }
            }
            if (all) { _out.Append(sb); return; }
            _out.Append(kind == '^' ? "^(" : "_(").Append(arg).Append(')');
        }

        private string ReadRawGroup()
        {
            while (_i < _s.Length && _s[_i] == ' ') _i++;
            if (_i >= _s.Length) return "";
            if (_s[_i] == '{')
            {
                var depth = 1;
                var start = ++_i;
                while (_i < _s.Length)
                {
                    if (_s[_i] == '{') depth++;
                    else if (_s[_i] == '}')
                    {
                        depth--;
                        if (depth == 0)
                        {
                            var raw = _s.Substring(start, _i - start);
                            _i++;
                            return raw;
                        }
                    }
                    _i++;
                }
                return _s[start..];
            }
            if (_s[_i] == '\\')
            {
                _i++;
                var st = _i;
                while (_i < _s.Length && char.IsLetter(_s[_i])) _i++;
                if (_i == st && _i < _s.Length) { var ch = _s[_i].ToString(); _i++; return ch; }
                return _s[st.._i];
            }
            var one = _s[_i].ToString();
            _i++;
            return one;
        }

        private string ReadArg()
        {
            while (_i < _s.Length && _s[_i] == ' ') _i++;
            if (_i >= _s.Length) return "";
            if (_s[_i] == '{')
            {
                _i++;
                var sb = new StringBuilder();
                var depth = 1;
                while (_i < _s.Length && depth > 0)
                {
                    var c = _s[_i];
                    if (c == '{') { depth++; _i++; sb.Append('{'); }
                    else if (c == '}') { depth--; _i++; if (depth > 0) sb.Append('}'); }
                    else { sb.Append(c); _i++; }
                }
                return new Parser(sb.ToString()).Run();
            }
            if (_s[_i] == '\\')
            {
                var start = _i;
                _i++;
                if (_i < _s.Length && !char.IsLetter(_s[_i])) { var ch = _s[_i].ToString(); _i++; return new Parser("\\" + ch).Run(); }
                while (_i < _s.Length && char.IsLetter(_s[_i])) _i++;
                return new Parser(_s[start.._i]).Run();
            }
            var one = _s[_i].ToString();
            _i++;
            return new Parser(one).Run();
        }

        private void ParseCommand()
        {
            _i++; // backslash
            if (_i >= _s.Length) { _out.Append('\\'); return; }
            if (!char.IsLetter(_s[_i]))
            {
                var ch = _s[_i++];
                switch (ch)
                {
                    case ',': case ';': case ':': case '!': case ' ': _out.Append(' '); break;
                    case '\\': _out.Append(IsMatrixEnv() ? "; " : (IsRowsEnv() ? "; " : " ")); break;
                    case '{': _out.Append('{'); break;
                    case '}': _out.Append('}'); break;
                    case '%': _out.Append('%'); break;
                    case '$': _out.Append('$'); break;
                    case '#': _out.Append('#'); break;
                    case '&': _out.Append('&'); break;
                    case '_': _out.Append('_'); break;
                    case '|': _out.Append("‖"); break;
                    default: _out.Append(ch); break;
                }
                return;
            }

            var start = _i;
            while (_i < _s.Length && char.IsLetter(_s[_i])) _i++;
            var name = _s[start.._i];

            if (name == "left" || name == "right" || name == "middle")
            {
                if (_i < _s.Length && _s[_i] == '.') _i++;
                return;
            }
            if (name == "begin")
            {
                var env = ReadRawGroup();
                _envs.Add(env);
                if (env is "pmatrix" or "matrix" or "bmatrix" or "Bmatrix" or "smallmatrix" or "array") _out.Append('[');
                else if (env == "cases") _out.Append('{');
                return;
            }
            if (name == "end")
            {
                var env = ReadRawGroup();
                if (_envs.Count > 0) _envs.RemoveAt(_envs.Count - 1);
                if (env is "pmatrix" or "matrix" or "bmatrix" or "Bmatrix" or "smallmatrix" or "array") _out.Append(']');
                else if (env == "cases") _out.Append('}');
                return;
            }
            if (name is "frac" or "dfrac" or "tfrac" or "cfrac")
            {
                var a = ReadArg();
                var b = ReadArg();
                _out.Append(WrapFraction(a)).Append('/').Append(WrapFraction(b));
                return;
            }
            if (name is "sqrt")
            {
                while (_i < _s.Length && _s[_i] == ' ') _i++;
                var index = "";
                if (_i < _s.Length && _s[_i] == '[')
                {
                    var end = _s.IndexOf(']', _i + 1);
                    if (end > 0)
                    {
                        index = new Parser(_s[(_i + 1)..end]).Run();
                        _i = end + 1;
                    }
                }
                var a = ReadArg();
                if (index.Length > 0)
                {
                    var sup = new StringBuilder();
                    var ok = true;
                    foreach (var ch in index)
                    {
                        if (Superscripts.TryGetValue(ch, out var mapped)) sup.Append(mapped);
                        else { ok = false; break; }
                    }
                    _out.Append(ok ? sup.ToString() : "[" + index + "]");
                }
                _out.Append('√');
                if (a.Length <= 1 || IsSimpleToken(a)) _out.Append(a);
                else _out.Append('(').Append(a).Append(')');
                return;
            }
            if (name is "binom" or "dbinom" or "tbinom")
            {
                var n = ReadArg();
                var k = ReadArg();
                _out.Append("C(").Append(n).Append(", ").Append(k).Append(')');
                return;
            }
            if (name is "tag" or "label" or "ref" or "eqref" or "color" or "textcolor" or "vspace" or "hspace" or "raisebox" or "rule")
            {
                if (name == "textcolor") { _ = ReadRawGroup(); _ = ReadArg(); return; }
                if (name == "tag") { var tag = ReadRawGroup(); if (tag.Length > 0) _out.Append(" (").Append(tag).Append(')'); return; }
                _ = ReadRawGroup();
                if (name is "raisebox") _ = ReadArg();
                return;
            }
            if (name is "not")
            {
                var next = ReadArg();
                _out.Append("¬").Append(next);
                return;
            }
            if (TextCommands.Contains(name))
            {
                var arg = ReadArg();
                _out.Append(arg);
                return;
            }
            if (KeepArgCommands.Contains(name))
            {
                var arg = ReadArg();
                if (name == "vec" || name == "overrightarrow") _out.Append(arg).Append("→");
                else _out.Append(arg);
                return;
            }
            if (Symbols.TryGetValue(name, out var symbol))
            {
                _out.Append(symbol);
                return;
            }
            // Unknown command: keep its name as text (drop the backslash).
            _out.Append(name);
        }

        private static bool IsSimpleToken(string text)
        {
            if (text.Length == 0 || text.Length > 2) return false;
            foreach (var c in text)
                if (!char.IsLetterOrDigit(c)) return false;
            return true;
        }

        private static string WrapFraction(string part)
        {
            if (part.Length == 0) return "";
            if (part.Length == 1 || IsSimpleToken(part)) return part;
            return "(" + part + ")";
        }
    }
}
