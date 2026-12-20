"""Строго ЧБ HTML/CSS-рендер ответов со студийной типографикой (IBM Plex Sans + JetBrains Mono + Unbounded)."""

from __future__ import annotations

import html
import re

from .theme import FONT_MONO_NAME, FONT_PIXEL_NAME, FONT_UI_NAME, ThemePalette, get_palette

_THINK_RE = re.compile(r"<<<\s*THINK\s*>>>(.*?)(?:<<<\s*END_THINK\s*>>>|\Z)", re.S | re.I)
_ANCHOR_RE = re.compile(r"<<<\s*ANCHORS\s*>>>(.*?)(?:<<<\s*END_ANCHORS\s*>>>|\Z)", re.S | re.I)
_INLINE_RE = re.compile(r"(\*\*.+?\*\*|__.+?__|`[^`\n]+`)")
_HEADING_RE = re.compile(r"^\s{0,3}#{1,6}\s+(.*)$")
_BULLET_RE = re.compile(r"^(\s*)([-*+•])\s+(.*)$")
_NUM_RE = re.compile(r"^\s*(\d+)[.)]\s+(.*)$")
_ANSWERS_HDR_RE = re.compile(r"^\s*(?:\*\*|#{1,4}\s*)?(?:ответы|ответ|answers?)\s*:?\s*(?:\*\*)?\s*$", re.I)
_EXPLAIN_HDR_RE = re.compile(
    r"^\s*(?:\*\*|#{1,4}\s*)?(?:пояснения|объяснения|разбор|explanations?)\s*:?\s*(?:\*\*)?\s*$", re.I
)
_OPT_PREFIX_EXPLICIT_RE = re.compile(
    r"^(?:\*\*)?(?:ответ|вариант|option|ans(?:wer)?)\s*№?\s*"
    r"((?:\d{1,2}|[А-ЯЁа-яёA-Za-z])(?:\s*[,;/]\s*(?:\d{1,2}|[А-ЯЁа-яёA-Za-z]))*)"
    r"\s*(?:\*\*)?\s*(?:[).:—–-]\s*|\s+|$)(.*)$",
    re.I,
)
_OPT_PREFIX_PAREN_RE = re.compile(
    r"^(?:\*\*)?((?:\d{1,2}|[А-ЯЁа-яёA-Za-z])(?:\s*[,;/]\s*(?:\d{1,2}|[А-ЯЁа-яёA-Za-z]))*)\)"
    r"(?:\*\*)?\s*(.*)$"
)


def split_option_and_text(raw: str) -> tuple[str, str]:
    """Извлечь (номер/букву варианта ответа, чистый текст ответа) без ложных срабатываний на формулах."""
    s = (raw or "").strip()
    if not s:
        return "", ""
    for rx in (_OPT_PREFIX_EXPLICIT_RE, _OPT_PREFIX_PAREN_RE):
        m = rx.match(s)
        if not m:
            continue
        raw_opt = m.group(1).strip()
        rest = m.group(2).strip()
        tokens = [t.strip().upper() for t in re.split(r"\s*[,;/]\s*", raw_opt) if t.strip()]
        if not tokens:
            continue
        # Отсекаем абсурдные числа > 20, чтобы не принять вычисленный ответ вроде "42)" за номер варианта
        if any(t.isdigit() and (int(t) <= 0 or int(t) > 20) for t in tokens):
            continue
        return ", ".join(tokens), rest
    return "", s


def strip_service_blocks(text: str) -> str:
    """Убрать из видимого текста скрытые блоки <<<THINK>>> и <<<ANCHORS>>>."""
    if not text:
        return ""
    cleaned = _THINK_RE.sub("", text)
    cleaned = _ANCHOR_RE.sub("", cleaned)
    cleaned = re.sub(r"\n{3,}", "\n\n", cleaned)
    return cleaned.strip()


def is_in_thinking_phase(text: str) -> bool:
    """True, если модель сейчас пишет скрытый черновик <<<THINK>>> до первых ответов."""
    if not text:
        return False
    upper = text.upper()
    return "<<<THINK>>>" in upper and "<<<END_THINK>>>" not in upper and not strip_service_blocks(text)


def _format_inline(text: str, p: ThemePalette, *, in_answer_card: bool = False) -> str:
    out: list[str] = []
    pos = 0
    strong_fg = p.ans_card_text if in_answer_card else p.body_heading
    code_bg = "#1E1E1E" if in_answer_card else p.code_inline_bg
    code_fg = "#FFFFFF" if in_answer_card else p.code_inline_fg
    for m in _INLINE_RE.finditer(text):
        if m.start() > pos:
            out.append(html.escape(text[pos : m.start()]))
        tok = m.group(0)
        if (tok.startswith("**") and tok.endswith("**") or tok.startswith("__") and tok.endswith("__")) and len(tok) > 4:
            out.append(f'<span style="color:{strong_fg};font-weight:700;">{html.escape(tok[2:-2])}</span>')
        elif tok.startswith("`") and tok.endswith("`") and len(tok) > 2:
            out.append(
                f'<code style="font-family:\'{FONT_MONO_NAME}\',Consolas,monospace;'
                f'background:{code_bg};color:{code_fg};'
                f'padding:1px 5px;border-radius:3px;font-size:12px;">{html.escape(tok[1:-1])}</code>'
            )
        else:
            out.append(html.escape(tok))
        pos = m.end()
    if pos < len(text):
        out.append(html.escape(text[pos:]))
    return "".join(out)


def split_sections(clean_text: str) -> tuple[list[str], list[str]]:
    """Разделить ответ на верхнюю сводку «Ответы» и нижний блок «Пояснения»."""
    lines = clean_text.replace("\r\n", "\n").replace("\r", "\n").split("\n")
    answers: list[str] = []
    body: list[str] = []
    section = "none"
    for line in lines:
        if _ANSWERS_HDR_RE.match(line):
            section = "answers"
            continue
        if _EXPLAIN_HDR_RE.match(line):
            section = "explain"
            continue
        if section == "answers":
            if not line.strip() and answers:
                section = "after_answers"
            elif line.strip():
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
