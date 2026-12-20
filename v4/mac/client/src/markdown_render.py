"""Строго ЧБ HTML/CSS-рендер ответов со студийной типографикой (IBM Plex Sans + JetBrains Mono + Unbounded)."""

from __future__ import annotations

import html
import re

from .theme import FONT_MONO_NAME, FONT_PIXEL_NAME, FONT_UI_NAME, ThemePalette, get_palette

_THINK_RE = re.compile(
    r"<<<\s*THINK\s*>>>(.*?)(?:<<<\s*END_THINK\s*>>>|(?=\n\s*(?:\*\*|#{1,4}\s*)?(?:ответы|ответ|answers?)\s*:?)|\Z)",
    re.S | re.I,
)
_XML_THINK_RE = re.compile(r"<\s*(think|thought)\s*>.*?(?:<\s*/\s*\1\s*>|\Z)", re.S | re.I)
_ANCHOR_RE = re.compile(
    r"<<<\s*ANCHORS\s*>>>(.*?)(?:<<<\s*END_ANCHORS\s*>>>|(?=\n\s*(?:\*\*|#{1,4}\s*)?(?:пояснения|объяснения|разбор|explanations?)\s*:?)|\Z)",
    re.S | re.I,
)
_INLINE_RE = re.compile(r"(\*\*.+?\*\*|(?<!\w)__(?!_).+?(?<!_)__(?!\w)|`[^`\n]+`)")
_HEADING_RE = re.compile(r"^\s{0,3}#{1,6}\s+(.*)$")
_BULLET_RE = re.compile(r"^(\s*)([-*+•])\s+(.*)$")
_NUM_RE = re.compile(r"^\s*(?:\*\*)?(\d+)[.)]\s+(.*)$")
_ANSWERS_HDR_RE = re.compile(
    r"^\s*(?:\*\*|#{1,4}\s*)?(?:ответы|ответ|answers?)\s*:?\s*(?:\*\*)?\s*(.*)$", re.I
)
_EXPLAIN_HDR_RE = re.compile(
    r"^\s*(?:\*\*|#{1,4}\s*)?(?:пояснения|объяснения|разбор|explanations?)\s*:?\s*(?:\*\*)?\s*(.*)$", re.I
)
_OPT_SEP_PAT = r"(?:\s*(?:[,;/+&]|\bи\b|\band\b)\s*)"
_OPT_TOK_PAT = r"(?:\d{1,2}|[А-ЯЁа-яёA-Za-z])"
_OPT_PREFIX_EXPLICIT_RE = re.compile(
    rf"^(?:\*\*)?(?:ответ|вариант|option|ans(?:wer)?)\s*(?:№\s*|:?\s*|[—–-]\s*)"
    rf"({_OPT_TOK_PAT}(?:{_OPT_SEP_PAT}{_OPT_TOK_PAT})*)"
    r"\s*(?:\*\*)?\s*([).:—–-]\s*|\s+|$)(.*)$",
    re.I,
)
_OPT_PREFIX_PAREN_RE = re.compile(
    rf"^(?:\*\*)?({_OPT_TOK_PAT}(?:{_OPT_SEP_PAT}{_OPT_TOK_PAT})*)\)"
    r"(?:\*\*)?\s*(.*)$",
    re.I,
)
_OPEN_VALUE_NEXT_RE = re.compile(
    r"^(?:[=+\-*/<>≈≤≥±×·°%]|(?:см|мм|м|км|кг|г|мг|с|сек|мин|ч|м/с|км/ч|в|мв|кв|а|ма|ом|ком|вт|квт|дж|кдж|н|кн|па|кпа|мпа|гц|кгц|мгц|к|рад|моль|л|мл|шт|руб|₽)\b)",
    re.I,
)
_FRAC_RE = re.compile(r"\\frac\s*\{([^{}]+)\}\s*\{([^{}]+)\}")
_SQRT_RE = re.compile(r"\\sqrt\s*\{([^{}]+)\}")
_SIMPLE_ATOM_RE = re.compile(r"^[A-Za-zА-Яа-яЁё0-9_.]+$")
_LATEX_SUBS: tuple[tuple[re.Pattern[str], str], ...] = (
    (re.compile(r"\\times\b"), "×"),
    (re.compile(r"\\cdot\b"), "·"),
    (re.compile(r"\\leq?\b"), "≤"),
    (re.compile(r"\\geq?\b"), "≥"),
    (re.compile(r"\\neq?\b"), "≠"),
    (re.compile(r"\\approx\b"), "≈"),
    (re.compile(r"\\pm\b"), "±"),
    (re.compile(r"\\infty\b"), "∞"),
    (re.compile(r"\\implies\b|\\Rightarrow\b"), "⇒"),
    (re.compile(r"\\iff\b|\\Leftrightarrow\b"), "⇔"),
    (re.compile(r"\\(?:right|to)arrow\b|\\to\b"), "→"),
    (re.compile(r"\\forall\b"), "∀"),
    (re.compile(r"\\exists\b"), "∃"),
    (re.compile(r"\\notin\b"), "∉"),
    (re.compile(r"\\in\b"), "∈"),
    (re.compile(r"\\subseteq\b"), "⊆"),
    (re.compile(r"\\subset\b"), "⊂"),
    (re.compile(r"\\cup\b"), "∪"),
    (re.compile(r"\\cap\b"), "∩"),
    (re.compile(r"\\emptyset\b|\\varnothing\b"), "∅"),
    (re.compile(r"\\int\b"), "∫"),
    (re.compile(r"\\sum\b"), "∑"),
    (re.compile(r"\\prod\b"), "∏"),
    (re.compile(r"\\pi\b"), "π"),
    (re.compile(r"\\alpha\b"), "α"),
    (re.compile(r"\\beta\b"), "β"),
    (re.compile(r"\\gamma\b"), "γ"),
    (re.compile(r"\\delta\b"), "δ"),
    (re.compile(r"\\Delta\b"), "Δ"),
    (re.compile(r"\\lambda\b"), "λ"),
    (re.compile(r"\\omega\b"), "ω"),
    (re.compile(r"\\Omega\b"), "Ω"),
    (re.compile(r"\\mu\b"), "μ"),
    (re.compile(r"\\phi\b|\\varphi\b"), "φ"),
    (re.compile(r"\\theta\b"), "θ"),
    (re.compile(r"\\sigma\b"), "σ"),
    (re.compile(r"\\left|\\right"), ""),
    (re.compile(r"\\text\s*\{([^{}]+)\}"), r"\1"),
    (re.compile(r"\\mathrm\s*\{([^{}]+)\}"), r"\1"),
)


def _fmt_frac(m: re.Match[str]) -> str:
    num = m.group(1).strip()
    den = m.group(2).strip()
    ns = num if _SIMPLE_ATOM_RE.match(num) else f"({num})"
    ds = den if _SIMPLE_ATOM_RE.match(den) else f"({den})"
    return f"{ns}/{ds}"


def _fmt_sqrt(m: re.Match[str]) -> str:
    val = m.group(1).strip()
    return f"√{val}" if _SIMPLE_ATOM_RE.match(val) else f"√({val})"


def _normalize_latex_inline(text: str) -> str:
    """Конвертировать случайно просочившийся LaTeX в читаемый Unicode (вне inline-кода)."""
    if not text or ("\\" not in text and "$" not in text):
        return text
    out = re.sub(r"\$\$(.+?)\$\$", r"\1", text)
    out = re.sub(r"(?<!\\)\$([^$\n]+?)\$", r"\1", out)
    out = _FRAC_RE.sub(_fmt_frac, out)
    out = _SQRT_RE.sub(_fmt_sqrt, out)
    for rx, repl in _LATEX_SUBS:
        out = rx.sub(repl, out)
    return out


def split_option_and_text(raw: str) -> tuple[str, str]:
    """Извлечь (номер/букву варианта ответа, чистый текст ответа) без ложных срабатываний на формулах и величинах."""
    s = (raw or "").strip()
    if not s:
        return "", ""
    # 1) Явный префикс ("Ответ 2) ...", "Ответ: 1 и 3) ...", "Вариант Б — ...")
    m = _OPT_PREFIX_EXPLICIT_RE.match(s)
    if m:
        raw_opt = m.group(1).strip()
        delim = m.group(2) or ""
        rest = m.group(3).strip()
        tokens = [
            t.strip().upper()
            for t in re.split(r"\s*(?:[,;/+&]|\bи\b|\band\b)\s*", raw_opt, flags=re.I)
            if t.strip()
        ]
        has_punct_delim = any(ch in delim for ch in ").:—–-")
        looks_like_open_val = (not has_punct_delim) and bool(rest) and bool(_OPEN_VALUE_NEXT_RE.match(rest))
        if tokens and not looks_like_open_val and not any(t.isdigit() and (int(t) <= 0 or int(t) > 20) for t in tokens):
            # Убираем хвостовые "**" если строка целиком была обёрнута в bold ("**1. Ответ 2) текст**")
            if rest.endswith("**") and rest.count("**") % 2 == 1:
                rest = rest[:-2].strip()
            return ", ".join(tokens), rest
    # 2) Формат со скобкой ("2) ...", "1 и 3) ...", "Б) ...")
    m2 = _OPT_PREFIX_PAREN_RE.match(s)
    if m2:
        raw_opt = m2.group(1).strip()
        rest = m2.group(2).strip()
        tokens = [
            t.strip().upper()
            for t in re.split(r"\s*(?:[,;/+&]|\bи\b|\band\b)\s*", raw_opt, flags=re.I)
            if t.strip()
        ]
        if tokens and not any(t.isdigit() and (int(t) <= 0 or int(t) > 20) for t in tokens):
            if rest.endswith("**") and rest.count("**") % 2 == 1:
                rest = rest[:-2].strip()
            return ", ".join(tokens), rest
    return "", s


def strip_service_blocks(text: str) -> str:
    """Убрать из видимого текста скрытые блоки <<<THINK>>>, <think>/<thought> и <<<ANCHORS>>>."""
    if not text:
        return ""
    cleaned = _THINK_RE.sub("", text)
    cleaned = _XML_THINK_RE.sub("", cleaned)
    cleaned = _ANCHOR_RE.sub("", cleaned)
    cleaned = re.sub(r"\n{3,}", "\n\n", cleaned)
    return cleaned.strip()


def is_in_thinking_phase(text: str) -> bool:
    """True, если модель сейчас пишет скрытый черновик <<<THINK>>> или <think> до первых ответов."""
    if not text:
        return False
    upper = text.upper()
    in_custom = "<<<THINK>>>" in upper and "<<<END_THINK>>>" not in upper
    in_xml = ("<THINK>" in upper and "</THINK>" not in upper) or ("<THOUGHT>" in upper and "</THOUGHT>" not in upper)
    return (in_custom or in_xml) and not strip_service_blocks(text)


def _format_inline(text: str, p: ThemePalette, *, in_answer_card: bool = False) -> str:
    out: list[str] = []
    pos = 0
    strong_fg = p.ans_card_text if in_answer_card else p.body_heading
    code_bg = "#1E1E1E" if in_answer_card else p.code_inline_bg
    code_fg = "#FFFFFF" if in_answer_card else p.code_inline_fg
    for m in _INLINE_RE.finditer(text):
        if m.start() > pos:
            out.append(html.escape(_normalize_latex_inline(text[pos : m.start()])))
        tok = m.group(0)
        if (tok.startswith("**") and tok.endswith("**") or tok.startswith("__") and tok.endswith("__")) and len(tok) > 4:
            inner = _normalize_latex_inline(tok[2:-2])
            out.append(f'<span style="color:{strong_fg};font-weight:700;">{html.escape(inner)}</span>')
        elif tok.startswith("`") and tok.endswith("`") and len(tok) > 2:
            out.append(
                f'<code style="font-family:\'{FONT_MONO_NAME}\',Consolas,monospace;'
                f'background:{code_bg};color:{code_fg};'
                f'padding:1px 5px;border-radius:3px;font-size:12px;">{html.escape(tok[1:-1])}</code>'
            )
        else:
            out.append(html.escape(_normalize_latex_inline(tok)))
        pos = m.end()
    if pos < len(text):
        out.append(html.escape(_normalize_latex_inline(text[pos:])))
    return "".join(out)


def split_sections(clean_text: str) -> tuple[list[str], list[str]]:
    """Разделить ответ на верхнюю сводку «Ответы» и нижний блок «Пояснения»."""
    lines = clean_text.replace("\r\n", "\n").replace("\r", "\n").split("\n")
    answers: list[str] = []
    body: list[str] = []
    section = "none"
    n_lines = len(lines)
    for idx, line in enumerate(lines):
        ma = _ANSWERS_HDR_RE.match(line)
        if ma and section != "explain":
            section = "answers"
            inline_tail = (ma.group(1) or "").strip()
            if inline_tail:
                answers.append(inline_tail)
            continue
        me = _EXPLAIN_HDR_RE.match(line)
        if me:
            section = "explain"
            inline_tail = (me.group(1) or "").strip()
            if inline_tail:
                body.append(inline_tail)
            continue
        if section == "answers":
            if not line.strip():
                if answers:
                    # Не закрываем блок ответов на пустой строке, если следующая непустая строка продолжает нумерацию
                    next_nonblank = ""
                    for j in range(idx + 1, n_lines):
                        if lines[j].strip():
                            next_nonblank = lines[j].strip()
                            break
                    if not (next_nonblank and _NUM_RE.match(next_nonblank) and not _EXPLAIN_HDR_RE.match(next_nonblank)):
                        section = "after_answers"
            else:
                answers.append(line)
        else:
            body.append(line)
    return answers, body


def render_answer_html(raw_text: str, theme_name: str = "dark") -> str:
    """Собрать строго ЧБ HTML для QTextBrowser под активную тему (Void или Белая инверсия)."""
    clean = strip_service_blocks(raw_text)
    if not clean:
        return ""
    p = get_palette(theme_name)
    answers, body = split_sections(clean)
    ui_f = f"'{FONT_UI_NAME}','Segoe UI',sans-serif"
    mono_f = f"'{FONT_MONO_NAME}',Consolas,monospace"
    pix_f = f"'{FONT_PIXEL_NAME}','{FONT_MONO_NAME}',monospace"
    parts: list[str] = [f'<div style="font-family:{ui_f};font-size:13px;color:{p.body_text};line-height:1.52;">']

    if answers:
        rows_html: list[str] = []
        for line in answers:
            nm = _NUM_RE.match(line)
            if nm:
                q_num, rest = nm.group(1), nm.group(2).strip()
                if rest.endswith("**") and rest.count("**") % 2 == 1:
                    rest = rest[:-2].strip()
                opt, clean_rest = split_option_and_text(rest)
                q_badge = (
                    f'<span style="font-family:{mono_f};color:{p.text_muted};font-weight:700;font-size:11.5px;">'
                    f"№{html.escape(q_num)}</span>"
                    f'<span style="color:{p.text_muted};font-size:11.5px;"> → </span>'
                )
                if opt:
                    opt_chip = (
                        f'<span style="font-family:{mono_f};background:{p.ans_card_tag_bg};color:{p.ans_card_tag_fg};'
                        f'font-weight:700;font-size:12px;">'
                        f"&nbsp;{html.escape(opt)}&nbsp;</span>"
                    )
                    tail_html = (
                        f' <span style="color:{p.ans_card_text};font-weight:600;font-size:14px;">'
                        f"{_format_inline(clean_rest, p, in_answer_card=True)}</span>"
                        if clean_rest
                        else ""
                    )
                    rows_html.append(f'<div style="margin:6px 0;">{q_badge}{opt_chip}{tail_html}</div>')
                else:
                    rows_html.append(
                        f'<div style="margin:6px 0;">{q_badge}'
                        f'<span style="color:{p.ans_card_text};font-weight:600;font-size:14px;">'
                        f"{_format_inline(rest, p, in_answer_card=True)}</span></div>"
                    )
            else:
                rows_html.append(
                    f'<div style="margin:5px 0;color:{p.ans_card_text};font-weight:600;font-size:14px;">'
                    f"{_format_inline(line.strip(), p, in_answer_card=True)}</div>"
                )
        tag = "ОТВЕТЫ // INVERT" if not p.is_dark else "ОТВЕТЫ // 1-BIT"
        # width="78%" оставляет открытым правый карман, где на стене сидит 1-bit камера наблюдения!
        parts.append(
            f'<table width="78%" cellspacing="0" cellpadding="0" style="background:{p.ans_card_bg};'
            f'border:1px solid {p.ans_card_border};border-left:3px solid {p.ans_card_rail};'
            f'border-radius:2px;margin-bottom:12px;">'
            f'<tr><td style="padding:10px 14px;">'
            f'<div style="margin-bottom:7px;">'
            f'<span style="font-family:{pix_f};font-size:11px;font-weight:500;letter-spacing:1.0px;'
            f'background:{p.ans_card_tag_bg};color:{p.ans_card_tag_fg};padding:1px 7px;border-radius:1px;">'
            f"{tag}</span></div>"
            + "".join(rows_html)
            + "</td></tr></table>"
        )

    body_lines = body if answers else clean.replace("\r\n", "\n").split("\n")
    has_body = any(ln.strip() for ln in body_lines)
    if has_body:
        if answers:
            parts.append(
                f'<div style="font-family:{pix_f};font-size:11px;font-weight:700;letter-spacing:1.2px;'
                f'color:{p.text_muted};margin:6px 0 7px 2px;">ПОЯСНЕНИЯ // TRACE</div>'
            )
        in_code = False
        code_buf: list[str] = []
        for raw_line in body_lines:
            line = raw_line.rstrip()
            stripped = line.strip()
            if stripped.startswith("```"):
                if in_code:
                    code_html = html.escape("\n".join(code_buf))
                    code_bg = "rgba(10, 10, 10, 0.82)" if p.is_dark else "rgba(244, 244, 244, 0.84)"
                    parts.append(
                        f'<table width="80%" cellspacing="0" cellpadding="0" style="background:{code_bg};'
                        f'border:1px solid {p.code_block_border};border-radius:2px;margin:7px 0;">'
                        f'<tr><td style="padding:8px 11px;">'
                        f'<pre style="margin:0;font-family:{mono_f};font-size:11.5px;'
                        f'color:{p.code_block_fg};white-space:pre-wrap;line-height:1.45;">{code_html}</pre>'
                        f"</td></tr></table>"
                    )
                    code_buf.clear()
                    in_code = False
                else:
                    in_code = True
                continue
            if in_code:
                code_buf.append(line)
                continue
            if not stripped:
                parts.append('<div style="height:6px;"></div>')
                continue
            hm = _HEADING_RE.match(line)
            if hm:
                parts.append(
                    f'<div style="color:{p.body_heading};font-weight:700;font-size:13px;margin:8px 0 4px 0;">'
                    f"{_format_inline(hm.group(1).strip(), p)}</div>"
                )
                continue
            bm = _BULLET_RE.match(line)
            if bm:
                parts.append(
                    f'<div style="margin:3px 0 3px 6px;color:{p.body_text};">'
                    f'<span style="color:{p.body_bullet};font-weight:700;">■</span> '
                    f"{_format_inline(bm.group(3), p)}</div>"
                )
                continue
            nm = _NUM_RE.match(line)
            if nm and answers:
                parts.append(
                    f'<div style="margin:4px 0;color:{p.body_text};">'
                    f'<span style="font-family:{mono_f};color:{p.body_bullet};font-weight:700;font-size:12px;">'
                    f"{html.escape(nm.group(1)).zfill(2)}.</span> "
                    f"{_format_inline(nm.group(2), p)}</div>"
                )
                continue
            parts.append(f'<div style="margin:3px 0;color:{p.body_text};">{_format_inline(line, p)}</div>')
        if in_code and code_buf:
            code_html = html.escape("\n".join(code_buf))
            code_bg = "rgba(10, 10, 10, 0.82)" if p.is_dark else "rgba(244, 244, 244, 0.84)"
            parts.append(
                f'<table width="80%" cellspacing="0" cellpadding="0" style="background:{code_bg};'
                f'border:1px solid {p.code_block_border};border-radius:2px;margin:7px 0;">'
                f'<tr><td style="padding:8px 11px;">'
                f'<pre style="margin:0;font-family:{mono_f};font-size:11.5px;'
                f'color:{p.code_block_fg};white-space:pre-wrap;line-height:1.45;">{code_html}</pre>'
                f"</td></tr></table>"
            )

    parts.append("</div>")
    return "".join(parts)


def render_placeholder_html(title: str, subtitle: str, theme_name: str = "dark") -> str:
    p = get_palette(theme_name)
    code_tag = "VOID // 1-BIT · READY" if p.is_dark else "INVERT // 1-BIT · READY"
    pix_f = f"'{FONT_PIXEL_NAME}','{FONT_MONO_NAME}',monospace"
    ui_f = f"'{FONT_UI_NAME}','Segoe UI',sans-serif"
    return (
        f'<div style="text-align:center;margin-top:48px;font-family:{ui_f};">'
        f'<div style="font-family:{pix_f};font-size:11px;letter-spacing:1.4px;'
        f'color:{p.text_muted};margin-bottom:10px;">{code_tag}</div>'
        f'<div style="font-family:{pix_f};color:{p.text_primary};font-size:16px;font-weight:700;margin-bottom:8px;">'
        f"{html.escape(title)}</div>"
        f'<div style="color:{p.text_secondary};font-size:12px;line-height:1.6;">'
        f"{html.escape(subtitle).replace(chr(10), '<br>')}</div></div>"
    )


def render_error_html(title: str, detail: str, theme_name: str = "dark") -> str:
    p = get_palette(theme_name)
    err_bg = "#141414" if p.is_dark else "#F2F2F2"
    ui_f = f"'{FONT_UI_NAME}','Segoe UI',sans-serif"
    mono_f = f"'{FONT_MONO_NAME}',Consolas,monospace"
    return (
        f'<table width="100%" cellspacing="0" cellpadding="0" style="background:{err_bg};'
        f'border:1px solid {p.danger_border};border-left:3px solid {p.accent};border-radius:6px;margin-top:8px;">'
        f'<tr><td style="padding:12px 14px;font-family:{ui_f};">'
        f'<div style="font-family:{mono_f};color:{p.text_primary};font-size:11px;font-weight:700;'
        f'letter-spacing:0.8px;margin-bottom:5px;">[!] {html.escape(title.upper())}</div>'
        f'<div style="color:{p.danger_text};font-size:12px;line-height:1.45;">'
        f"{html.escape(detail)}</div></td></tr></table>"
    )
