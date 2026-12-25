"""Просмотр офисных документов в браузере: .docx и .xlsx/.xlsm/.xls -> HTML.

Рендер серверный, без JS-библиотек в браузере (страница открывается в <iframe sandbox>):
  * .docx        — mammoth (pip): семантический HTML (заголовки, списки, таблицы,
                   картинки как data:URL). Точная вёрстка Word не воспроизводится —
                   это просмотр содержимого, а не печать «как в Word».
  * .xlsx/.xlsm  — openpyxl (уже в зависимостях): значения (data_only), объединённые
                   ячейки, листы вкладками на CSS-радиокнопках (без скриптов).
  * .xls         — xlrd (уже в зависимостях): то же, только значения.

HTML-документ самодостаточен (стили внутри), в облаке показывается в iframe с
атрибутом sandbox (без allow-scripts) — скрипты и ссылки документа изолированы.
Ссылки в docx пропускаются только с безопасной схемой (http/https/mailto/tel/#).

Ограничения — чтобы не положить сервер и браузер большим файлом:
  файл > 40 МБ — отказ; лист — до 1000 строк x 60 столбцов (дальше обрезается
  с пометкой вверху листа); листов — до 30; одна ячейка — до 1000 символов.
"""
from __future__ import annotations

import datetime as _dt
import html as _html
import io
import os
import re
import xml.etree.ElementTree as ET
import zipfile

DOCX_EXTS = {"docx"}
XLSX_EXTS = {"xlsx", "xlsm"}          # openpyxl
XLS_EXTS = {"xls"}                     # xlrd
OFFICE_EXTS = DOCX_EXTS | XLSX_EXTS | XLS_EXTS

MAX_FILE = 40 * 1024 * 1024            # файл больше — 413
MAX_HTML = 24 * 1024 * 1024            # готовый HTML больше — 413 (не отдаём браузеру)
MAX_ROWS = 1000                        # строк на лист
MAX_COLS = 60                          # столбцов на лист
MAX_CELLS = 40000                      # ячеек на лист (защита от 1000x60 «широких»)
MAX_SHEETS = 30                        # листов в книге
MAX_CELL_TEXT = 1000                   # символов в одной ячейке
MAX_MERGE_SHEET_BYTES = 120 * 1024 * 1024   # xml листа больше — пропуски объединений не читаем


class OfficeError(Exception):
    """Ошибка с готовым HTTP-статусом для main.py."""
    status = 400


class Unsupported(OfficeError):
    status = 415


class TooBig(OfficeError):
    status = 413


class BadFile(OfficeError):
    status = 422


def ext_of(name: str) -> str:
    return os.path.splitext(name or "")[1].lstrip(".").lower()


def is_office(name: str) -> bool:
    return ext_of(name) in OFFICE_EXTS


# ---------------------------------------------------------------- docx

_ATTR_URL = re.compile(r"""\b(href|src)\s*=\s*(["'])(.*?)\2""", re.I | re.S)
_SAFE_URL = re.compile(r"^\s*(?:https?:|mailto:|tel:|#|data:image/)", re.I)


def _sanitize(html: str) -> str:
    """Оставить href/src только с безопасной схемой (javascript:/vbscript: и пр. — вон)."""
    def repl(m):
        attr, q, val = m.group(1), m.group(2), m.group(3)
        return m.group(0) if _SAFE_URL.match(val) else f'{attr}=="#"'
    return _ATTR_URL.sub(repl, html)


def _short(exc: BaseException) -> str:
    s = str(exc).strip().replace("\n", " ")
    return (s[:200] + "…") if len(s) > 200 else s


# Клавиши внутри iframe не всплывают в родительскую страницу: после клика по документу
# «← →» и Esc перестали бы работать. Мостик шлёт их родителю (gallery.js ловит postMessage).
# Работает только у галереи (iframe с allow-scripts без allow-same-origin — изолирован).
_BRIDGE = (
    "<script>(function(){document.addEventListener(\"keydown\",function(e){"
    "if(e.key===\"Escape\"||e.key===\"ArrowLeft\"||e.key===\"ArrowRight\"){"
    "try{parent.postMessage({__cloudLb:e.key},\"*\");}catch(err){}}},true);})();</script>"
)

# Телефон: если таблица листа шире экрана, уменьшаем её масштаб (CSS zoom), чтобы
# лист целиком помещался по ширине (как миниатюра Excel); читать — пинч-зумом пальцами.
# На ПК/планшете (innerWidth > 640) ничего не делает.
_FIT_SCRIPT = (
    "<script>(function(){"
    "function fit(){"
    "var tabs=document.querySelectorAll(\".tabs\");"
    "var small=window.innerWidth<=640;"
    "var tables=document.querySelectorAll(\"table\");"
    "for(var i=0;i<tables.length;i++){"
    "var t=tables[i], sc=t.closest(\".scroll\");"
    "t.style.zoom=\"\";"
    "if(!small||!sc)continue;"
    "var avail=sc.clientWidth-16;"
    "if(avail<=0)continue;"
    "var w=t.scrollWidth||t.getBoundingClientRect().width;"
    "if(w>avail+1){t.style.zoom=Math.max(avail/w,0.12);}"
    "sc.style.overflowX=(t.getBoundingClientRect().width<=sc.clientWidth+1)?\"hidden\":\"\";"
    "}"
    "}"
    "document.addEventListener(\"change\",function(){setTimeout(fit,30);});"
    "window.addEventListener(\"resize\",function(){setTimeout(fit,30);});"
    "window.addEventListener(\"orientationchange\",function(){setTimeout(fit,60);});"
    "fit();setTimeout(fit,120);"
    "})();</script>"
)

_DOCX_CSS = """
*{box-sizing:border-box}
html,body{margin:0;background:#fff;color:#1f2328}
body{font:15px/1.55 -apple-system,"Segoe UI",Roboto,Arial,sans-serif}
.doc{max-width:860px;margin:0 auto;padding:26px 32px 60px}
.doc h1,.doc h2,.doc h3,.doc h4,.doc h5,.doc h6{line-height:1.25;margin:1.1em 0 .45em;font-weight:650}
.doc h1{font-size:1.85em}.doc h2{font-size:1.5em}.doc h3{font-size:1.25em}
.doc h4{font-size:1.08em}.doc h5,.doc h6{font-size:1em}
.doc h1:first-child,.doc h2:first-child,.doc p:first-child{margin-top:0}
.doc p{margin:.55em 0}
.doc a{color:#1f6feb;overflow-wrap:break-word}
.doc table{border-collapse:collapse;margin:.8em 0;max-width:100%}
.doc td,.doc th{border:1px solid #b8bfc8;padding:4px 8px;vertical-align:top}
.doc td p,.doc th p{margin:.2em 0}
.doc img{max-width:100%;height:auto}
.doc ul,.doc ol{padding-left:1.7em;margin:.55em 0}
.doc li{margin:.2em 0}
.doc blockquote{margin:.8em 0;padding:2px 12px;border-left:3px solid #d0d7de;color:#57606a}
.doc pre{background:#f6f8fa;padding:10px 12px;border-radius:6px;overflow:auto}
.doc code{background:#f6f8fa;padding:1px 4px;border-radius:4px;font:.92em ui-monospace,Consolas,monospace}
.doc hr{border:none;border-top:1px solid #d0d7de;margin:1.2em 0}
.doc sup{font-size:.75em}
.doc p,.doc li,.doc td,.doc th{overflow-wrap:break-word}
@media (max-width:640px){
  .doc{padding:16px 14px 44px}
  .doc h1{font-size:1.5em}.doc h2{font-size:1.28em}.doc h3{font-size:1.15em}
}
"""


def _docx_page(name: str, body: str) -> str:
    return (
        "<!DOCTYPE html><html lang=\"ru\"><head><meta charset=\"utf-8\">"
        "<meta name=\"viewport\" content=\"width=device-width,initial-scale=1\">"
        f"<title>{_html.escape(name)}</title><style>{_DOCX_CSS}</style></head>"
        f"<body><article class=\"doc\">{body}</article>{_BRIDGE}</body></html>"
    )


def _render_docx(abs_path: str, name: str) -> str:
    try:
        import mammoth                       # pip install mammoth
    except Exception as exc:
        raise Unsupported("Просмотр .docx недоступен: на сервере не установлен пакет mammoth") from exc
    try:
        with open(abs_path, "rb") as fh:
            res = mammoth.convert_to_html(fh)
    except Exception as exc:
        raise BadFile("Не удалось прочитать документ Word: " + _short(exc)) from exc
    body = _sanitize(res.value or "")
    if not body.strip():
        body = "<p style=\"color:#57606a\">Документ пустой или в нём нет текста</p>"
    return _docx_page(name, body)


# ---------------------------------------------------------------- таблицы (xlsx / xls)

_TABLE_CSS = """
*{box-sizing:border-box}
html,body{margin:0;height:100%;background:#fff;color:#1f2328}
body{font:13px/1.4 -apple-system,"Segoe UI",Roboto,Arial,sans-serif}
.tabs{display:flex;flex-direction:column;height:100%;background:#fff}
.tabs>input{position:absolute;opacity:0;width:0;height:0}
.tabbar{display:flex;flex-wrap:wrap;gap:6px;padding:6px 8px 0;background:#eef1f5;border-bottom:1px solid #d0d7de}
.tabbar label{padding:6px 14px;border:1px solid #d0d7de;border-bottom:none;border-radius:8px 8px 0 0;
  background:#e2e7ee;cursor:pointer;font-size:13px;max-width:280px;overflow:hidden;
  text-overflow:ellipsis;white-space:nowrap;position:relative;top:1px}
.panes{flex:1;min-height:0;display:flex;flex-direction:column;background:#fff}
.pane{display:none;flex:1;min-height:0;flex-direction:column;width:100%}
.warn{padding:6px 12px;background:#fff8e1;border-bottom:1px solid #f0d58c;color:#6b5300;font-size:12px}
.scroll{flex:1;min-height:0;overflow:auto;padding:10px 12px 30px;background:#fff}
table{border-collapse:collapse;font-size:12.5px;width:max-content;min-width:100%}
th,td{border:1px solid #d5dae1;padding:3px 7px;vertical-align:top;white-space:pre-wrap;
  overflow-wrap:break-word;max-width:460px}
thead th{position:sticky;top:0;background:#eef1f5;color:#57606a;font-weight:600;text-align:center;z-index:2}
th.rn{position:sticky;left:0;background:#f2f4f7;color:#8a929c;font-weight:400;text-align:right;
  min-width:40px;z-index:1}
thead th.rn{z-index:3}
td.n{text-align:right;white-space:nowrap}
tr:hover td{background:#f6f9fe}
td.empty{background:#fbfbfc}
@media (min-width:641px){
  /* ПК: лист вписывается в окно (столбцы сжимаются, текст переносится), но не уже 64px —
     шире окна лист (много столбцов) по-прежнему скроллится по горизонтали */
  table{width:100%;min-width:0}
  th,td{min-width:64px;overflow-wrap:anywhere}
  th.rn,td.rn{min-width:40px}
}
@media (max-width:640px){
  th,td{padding:2px 6px}
  .scroll{padding:8px 8px 24px}
  .tabbar label{padding:5px 10px;font-size:12px}
}
"""


def _col_letter(n: int) -> str:
    """1 -> A, 27 -> AA."""
    s = ""
    while n > 0:
        n, r = divmod(n - 1, 26)
        s = chr(65 + r) + s
    return s


def _fmt_num(v: float, numfmt: str = "") -> str:
    fmt = (numfmt or "").lower()
    if "%" in fmt:
        return f"{v * 100:.4g}".rstrip("0").rstrip(".") + "%"
    if v.is_integer() and abs(v) < 1e15:
        return str(int(v))
    s = f"{v:.10g}"
    if "e" in s or "E" in s:
        s = f"{v:.4f}".rstrip("0").rstrip(".")
    return s


def _fmt_value(v, numfmt: str = "") -> tuple[str, bool]:
    """(текст ячейки, числовая ли она — для выравнивания вправо)."""
    if v is None:
        return "", False
    if isinstance(v, bool):
        return ("ИСТИНА" if v else "ЛОЖЬ"), False
    if isinstance(v, _dt.datetime):
        if (v.hour, v.minute, v.second) == (0, 0, 0):
            return v.strftime("%d.%m.%Y"), False
        return v.strftime("%d.%m.%Y %H:%M"), False
    if isinstance(v, _dt.date):
        return v.strftime("%d.%m.%Y"), False
    if isinstance(v, _dt.time):
        return v.strftime("%H:%M:%S"), False
    if isinstance(v, _dt.timedelta):
        return str(v), False
    if isinstance(v, float):
        return _fmt_num(v, numfmt), True
    if isinstance(v, int):
        return str(v), True
    if isinstance(v, bytes):
        v = v.decode("utf-8", "replace")
    s = str(v)
    if len(s) > MAX_CELL_TEXT:
        s = s[:MAX_CELL_TEXT] + "…"
    return s, False


def _normalize_rows(rows: list[list[tuple[str, bool]]]) -> tuple[list[list[tuple[str, bool]]], int]:
    """Убрать пустые хвосты строк, выровнять все строки по ширине; вернуть (rows, ncols)."""
    ncols = 0
    for r in rows:
        while r and r[-1][0] == "":
            r.pop()
        ncols = max(ncols, len(r))
    for r in rows:
        if len(r) < ncols:
            r.extend([("", False)] * (ncols - len(r)))
    return rows, ncols


def _clamp_merges(merges, nrows: int, ncols: int):
    """[(r, c, rs, cs)] (0-based) -> ({ (r,c): (rs,cs) }, covered_set).

    covered — ячейки, которые рисует соседний top-left (сами top-left в него НЕ входят,
    иначе пропали бы их значения); пересекающиеся объединения отбрасываются.
    """
    spans: dict[tuple[int, int], tuple[int, int]] = {}
    covered: set[tuple[int, int]] = set()
    occupied: set[tuple[int, int]] = set()
    for r, c, rs, cs in merges:
        if r >= nrows or c >= ncols or rs < 1 or cs < 1:
            continue
        rs = min(rs, nrows - r)
        cs = min(cs, ncols - c)
        if rs <= 1 and cs <= 1:
            continue
        cells = [(rr, cc) for rr in range(r, r + rs) for cc in range(c, c + cs)]
        if any(x in occupied for x in cells):
            continue
        occupied.update(cells)
        covered.update(x for x in cells if x != (r, c))
        spans[(r, c)] = (rs, cs)
    return spans, covered


def _sheet_table(rows, ncols: int, merges) -> str:
    """HTML-таблица листа: буквы столбцов и номера строк, объединённые ячейки."""
    spans, covered = _clamp_merges(merges, len(rows), ncols)
    out = ["<table><thead><tr><th class=\"rn\"></th>"]
    out.extend(f"<th>{_col_letter(i + 1)}</th>" for i in range(ncols))
    out.append("</tr></thead><tbody>")
    for r, row in enumerate(rows):
        out.append(f"<tr><th class=\"rn\">{r + 1}</th>")
        for c in range(ncols):
            if (r, c) in covered:
                continue
            text, is_num = row[c] if c < len(row) else ("", False)
            attrs = ""
            if (r, c) in spans:
                rs, cs = spans[(r, c)]
                if rs > 1:
                    attrs += f" rowspan=\"{rs}\""
                if cs > 1:
                    attrs += f" colspan=\"{cs}\""
            cls = ""
            if is_num:
                cls = " class=\"n\""
            elif text == "":
                cls = " class=\"empty\""
            out.append(f"<td{attrs}{cls}>{_html.escape(text)}</td>")
        out.append("</tr>")
    out.append("</tbody></table>")
    return "".join(out)


def _sheets_page(name: str, sheets: list[dict]) -> str:
    """sheets: [{title, rows, ncols, merges, warns: [str]}] — листы вкладками на CSS-радиокнопках."""
    multi = len(sheets) > 1
    css = _TABLE_CSS
    body: list[str] = []
    if multi:
        radios = []
        labels = []
        for i, sh in enumerate(sheets):
            checked = " checked" if i == 0 else ""
            title = _html.escape(sh["title"] or f"Лист {i + 1}")
            radios.append(f"<input type=\"radio\" name=\"s\" id=\"sh{i}\"{checked}>")
            labels.append(f"<label for=\"sh{i}\" title=\"{title}\">{title}</label>")
            css += (f"#sh{i}:checked ~ .tabbar label[for=\"sh{i}\"]{{background:#fff;font-weight:600}}"
                    f"#sh{i}:checked ~ .panes .p{i}{{display:flex}}")
        body.append("<div class=\"tabs\">" + "".join(radios)
                    + "<div class=\"tabbar\">" + "".join(labels) + "</div>")
    else:
        css += ".pane{display:flex}"
        body.append("<div class=\"tabs\">")
    panes = ["<div class=\"panes\">"]
    for i, sh in enumerate(sheets):
        pane = [f"<section class=\"pane p{i}\">"]
        if sh.get("warns"):
            pane.append(f"<div class=\"warn\">{_html.escape(' · '.join(sh['warns']))}</div>")
        pane.append("<div class=\"scroll\">" + _sheet_table(sh["rows"], sh["ncols"], sh["merges"])
                    + "</div></section>")
        panes.append("".join(pane))
    panes.append("</div></div>")
    body.append("".join(panes))
    return (
        "<!DOCTYPE html><html lang=\"ru\"><head><meta charset=\"utf-8\">"
        "<meta name=\"viewport\" content=\"width=device-width,initial-scale=1\">"
        f"<title>{_html.escape(name)}</title><style>{css}</style></head>"
        f"<body>{''.join(body)}{_BRIDGE}{_FIT_SCRIPT}</body></html>"
    )


def _xlsx_merges(abs_path: str) -> list[list[tuple[int, int, int, int]]]:
    """Объединённые ячейки по листам (в порядке листов книги): [(r, c, rs, cs)] 0-based.

    openpyxl в режиме read_only не отдаёт merged_cells, поэтому читаем <mergeCell>
    прямо из XML листов внутри zip. Любая ошибка = пустые объединения (не критично).
    """
    NS_MAIN = "{http://schemas.openxmlformats.org/spreadsheetml/2006/main}"
    NS_REL = "{http://schemas.openxmlformats.org/officeDocument/2006/relationships}"
    result: list[list[tuple[int, int, int, int]]] = []
    try:
        from openpyxl.utils import range_boundaries
        with zipfile.ZipFile(abs_path) as z:
            names = set(z.namelist())
            if "xl/workbook.xml" not in names:
                return []
            rels = {}
            if "xl/_rels/workbook.xml.rels" in names:
                with z.open("xl/_rels/workbook.xml.rels") as fh:
                    for _, el in ET.iterparse(fh, events=("end",)):
                        if el.tag.endswith("}Relationship"):
                            rels[el.attrib.get("Id", "")] = el.attrib.get("Target", "")
                            el.clear()
            parts: list[str] = []
            with z.open("xl/workbook.xml") as fh:
                for _, el in ET.iterparse(fh, events=("end",)):
                    if el.tag == NS_MAIN + "sheet":
                        rid = el.attrib.get(NS_REL + "id", "")
                        tgt = rels.get(rid, "")
                        if tgt:
                            tgt = tgt.lstrip("/")
                            if not tgt.startswith("xl/"):
                                tgt = "xl/" + tgt
                            parts.append(tgt)
                        el.clear()
            for part in parts:
                merges: list[tuple[int, int, int, int]] = []
                try:
                    info = z.getinfo(part)
                    if info.file_size and info.file_size <= MAX_MERGE_SHEET_BYTES:
                        with z.open(part) as fh:
                            for _, el in ET.iterparse(fh, events=("end",)):
                                if el.tag == NS_MAIN + "mergeCell":
                                    ref = el.attrib.get("ref", "")
                                    el.clear()
                                    if not ref:
                                        continue
                                    try:
                                        c1, r1, c2, r2 = range_boundaries(ref)
                                    except Exception:
                                        continue
                                    if None in (c1, r1, c2, r2):
                                        continue
                                    merges.append((r1 - 1, c1 - 1, r2 - r1 + 1, c2 - c1 + 1))
                                else:
                                    el.clear()
                except Exception:
                    pass
                result.append(merges)
    except Exception:
        return []
    return result


def _read_sheet_rows_xlsx(ws) -> tuple[list[list[tuple[str, bool]]], list[str]]:
    warns: list[str] = []
    rows: list[list[tuple[str, bool]]] = []
    truncated = False
    total = 0
    try:
        if (ws.max_column or 0) > MAX_COLS:
            warns.append(f"показаны первые {MAX_COLS} столбцов листа")
    except Exception:
        pass
    try:
        it = ws.iter_rows(min_row=1, max_row=MAX_ROWS + 1, max_col=MAX_COLS, values_only=False)
        for ri, row in enumerate(it):
            if ri >= MAX_ROWS or total >= MAX_CELLS:
                truncated = True
                break
            out_row: list[tuple[str, bool]] = []
            for cell in row:
                nf = getattr(cell, "number_format", "") or ""
                txt, isnum = _fmt_value(getattr(cell, "value", None), nf)
                out_row.append((txt, isnum))
            while out_row and out_row[-1][0] == "":      # хвост из пустых ячеек не считаем
                out_row.pop()
            total += len(out_row)
            rows.append(out_row)
    except Exception as exc:
        warns.append("часть листа не прочитана: " + _short(exc))
    if truncated:
        warns.insert(0, f"лист показан не полностью (первые {len(rows)} строк) — остальное в файле")
    return rows, warns


# <extLst> — необязательные расширения (МойОфис кладёт туда свои smNativeData внутрь
# font/patternFill/border). openpyxl 3.1 на них падает («PatternFill.__init__() got an
# unexpected keyword argument 'extLst'»), поэтому при ошибке чтения пересобираем книгу
# без <extLst> (значения и форматы чисел от этого не страдают).
_EXTL = re.compile(rb"<extLst\b[^>]*?>.*?</extLst>|<extLst\b[^>]*/>", re.S)


def _strip_extl(abs_path: str) -> bytes | None:
    """Копия xlsx в памяти с вырезанными <extLst> (None — если не получилось/нечего резать)."""
    try:
        out = io.BytesIO()
        changed = False
        with zipfile.ZipFile(abs_path) as zin, \
                zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as zout:
            for info in zin.infolist():
                data = zin.read(info.filename)
                if info.filename.endswith((".xml", ".rels")):
                    cleaned = _EXTL.sub(b"", data)
                    if cleaned != data:
                        changed = True
                        data = cleaned
                zout.writestr(info, data)
        return out.getvalue() if changed else None
    except Exception:
        return None


def _render_xlsx(abs_path: str, name: str) -> str:
    try:
        import openpyxl
    except Exception as exc:
        raise Unsupported("Просмотр .xlsx недоступен: на сервере не установлен openpyxl") from exc
    try:
        wb = openpyxl.load_workbook(abs_path, read_only=True, data_only=True)
    except Exception as exc:
        raw = _strip_extl(abs_path)
        if raw is None:
            raise BadFile("Не удалось открыть книгу Excel: " + _short(exc)) from exc
        try:
            wb = openpyxl.load_workbook(io.BytesIO(raw), read_only=True, data_only=True)
        except Exception as exc2:
            raise BadFile("Не удалось открыть книгу Excel: " + _short(exc2)) from exc2
    sheets: list[dict] = []
    try:
        all_merges = _xlsx_merges(abs_path)
        ws_list = list(wb.worksheets)
        if len(ws_list) > MAX_SHEETS:
            extra = len(ws_list) - MAX_SHEETS
            ws_list = ws_list[:MAX_SHEETS]
        else:
            extra = 0
        for si, ws in enumerate(ws_list):
            rows, warns = _read_sheet_rows_xlsx(ws)
            rows, ncols = _normalize_rows(rows)
            merges = all_merges[si] if si < len(all_merges) else []
            if not rows or ncols == 0:
                rows, ncols, merges = [["", False]], 1, []
                warns.append("лист пуст")
            if si == 0 and extra:
                warns.append(f"показаны первые {MAX_SHEETS} листов из {MAX_SHEETS + extra}")
            sheets.append({"title": ws.title or f"Лист {si + 1}", "rows": rows,
                           "ncols": ncols, "merges": merges, "warns": warns})
    finally:
        try:
            wb.close()
        except Exception:
            pass
    if not sheets:
        sheets = [{"title": "Лист 1", "rows": [[("", False)]], "ncols": 1, "merges": [], "warns": ["книга пустая"]}]
    return _sheets_page(name, sheets)


def _render_xls(abs_path: str, name: str) -> str:
    try:
        import xlrd
    except Exception as exc:
        raise Unsupported("Просмотр .xls недоступен: на сервере не установлен xlrd") from exc
    try:
        # formatting_info нужен только ради объединённых ячеек; если файл его не
        # переваривает — читаем без него (значения важнее объединений)
        try:
            wb = xlrd.open_workbook(abs_path, on_demand=True, formatting_info=True)
        except Exception:
            wb = xlrd.open_workbook(abs_path, on_demand=True)
    except Exception as exc:
        raise BadFile("Не удалось открыть книгу Excel (.xls): " + _short(exc)) from exc
    sheets: list[dict] = []
    try:
        sh_all = wb.sheets()
        extra = max(0, len(sh_all) - MAX_SHEETS)
        for si, sh in enumerate(sh_all[:MAX_SHEETS]):
            warns: list[str] = []
            if sh.ncols > MAX_COLS:
                warns.append(f"показаны первые {MAX_COLS} столбцов листа")
            n_rows = min(sh.nrows, MAX_ROWS)
            if sh.nrows > MAX_ROWS:
                warns.insert(0, f"лист показан не полностью (первые {n_rows} строк) — остальное в файле")
            rows: list[list[tuple[str, bool]]] = []
            for r in range(n_rows):
                if len(rows) * min(sh.ncols, MAX_COLS) >= MAX_CELLS:
                    warns.insert(0, f"лист показан не полностью (первые {len(rows)} строк) — остальное в файле")
                    break
                out_row: list[tuple[str, bool]] = []
                for c in range(min(sh.ncols, MAX_COLS)):
                    ct = sh.cell_type(r, c)
                    v = sh.cell_value(r, c)
                    if ct in (xlrd.XL_CELL_EMPTY, xlrd.XL_CELL_BLANK):
                        out_row.append(("", False))
                    elif ct == xlrd.XL_CELL_DATE:
                        try:
                            out_row.append(_fmt_value(xlrd.xldate_as_datetime(v, wb.datemode)))
                        except Exception:
                            out_row.append((str(v), False))
                    elif ct == xlrd.XL_CELL_BOOLEAN:
                        out_row.append(("ИСТИНА" if v else "ЛОЖЬ", False))
                    elif ct == xlrd.XL_CELL_ERROR:
                        out_row.append(("#ОШИБКА", False))
                    elif ct == xlrd.XL_CELL_NUMBER:
                        out_row.append(_fmt_value(float(v)))
                    else:
                        out_row.append(_fmt_value(v))
                rows.append(out_row)
            rows, ncols = _normalize_rows(rows)
            merges = [(rlo, clo, rhi - rlo, chi - clo)
                      for (rlo, rhi, clo, chi) in (sh.merged_cells or [])]
            if not rows or ncols == 0:
                rows, ncols, merges = [[("", False)]], 1, []
                warns.append("лист пуст")
            if si == 0 and extra:
                warns.append(f"показаны первые {MAX_SHEETS} листов из {MAX_SHEETS + extra}")
            sheets.append({"title": sh.name or f"Лист {si + 1}", "rows": rows,
                           "ncols": ncols, "merges": merges, "warns": warns})
    finally:
        try:
            wb.release_resources()
        except Exception:
            pass
    if not sheets:
        sheets = [{"title": "Лист 1", "rows": [[("", False)]], "ncols": 1, "merges": [], "warns": ["книга пустая"]}]
    return _sheets_page(name, sheets)


# ---------------------------------------------------------------- вход

def render(abs_path: str) -> dict:
    """HTML для просмотра документа. -> {"html": str, "kind": "docx"|"sheet", "name": str}.

    Исключения: OfficeError (Unsupported 415 / TooBig 413 / BadFile 422) — main.py
    превращает их в HTTPException с тем же статусом.
    """
    name = os.path.basename(abs_path)
    ext = ext_of(name)
    if ext not in OFFICE_EXTS:
        raise Unsupported("Просмотр поддерживается только для .docx, .xlsx, .xlsm, .xls")
    try:
        size = os.path.getsize(abs_path)
    except OSError as exc:
        raise BadFile("Не удалось прочитать файл") from exc
    if size > MAX_FILE:
        raise TooBig(f"Файл слишком большой для просмотра ({size // (1024 * 1024)} МБ, лимит "
                     f"{MAX_FILE // (1024 * 1024)} МБ) — скачайте его")
    if ext in DOCX_EXTS:
        kind, html = "docx", _render_docx(abs_path, name)
    elif ext in XLSX_EXTS:
        kind, html = "sheet", _render_xlsx(abs_path, name)
    else:
        kind, html = "sheet", _render_xls(abs_path, name)
    if len(html) > MAX_HTML:
        raise TooBig("Документ слишком большой для просмотра в браузере — скачайте файл")
    return {"html": html, "kind": kind, "name": name}
