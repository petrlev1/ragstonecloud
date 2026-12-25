"""Тесты просмотра офисных документов (.docx/.xlsx/.xls -> HTML).

Нужен запущенный локальный сервер (C:\\cloud\\cloud, 127.0.0.1:8080).
Фикстуры тест создаёт сам в папке `тест-офис` хранилища (root из config.json).
Авторизация — кука из config.json (пароль не трогаем).
Запуск: ./venv/Scripts/python.exe test_office.py
"""
import datetime
import http.cookiejar
import json
import os
import shutil
import sys
import urllib.error
import urllib.parse
import urllib.request

BASE = "http://127.0.0.1:8080"
ROOT = os.path.dirname(os.path.abspath(__file__))
FOLDER = "тест-офис"

ok = fail = 0


def check(name, cond, extra=""):
    global ok, fail
    if cond:
        ok += 1
        print(f"  OK   {name}")
    else:
        fail += 1
        print(f"  FAIL {name} {extra}")


def opener(cookie=True):
    jar = http.cookiejar.CookieJar()
    if cookie:
        cfg = json.load(open(os.path.join(ROOT, "config.json"), encoding="utf-8"))
        sys.path.insert(0, ROOT)
        from app import auth
        token = auth.make_token(cfg["secret"], 30)
        jar.set_cookie(http.cookiejar.Cookie(0, "cl_session", token, None, False,
                                             "127.0.0.1", False, False, "/", True,
                                             False, None, False, None, None, {}))
    return urllib.request.build_opener(urllib.request.HTTPCookieProcessor(jar))


def req(op, path, data=None, method=None):
    url = BASE + path
    body = json.dumps(data).encode() if data is not None else None
    r = urllib.request.Request(url, data=body, method=method or ("POST" if data else "GET"))
    if body:
        r.add_header("Content-Type", "application/json")
    try:
        with op.open(r, timeout=120) as resp:
            return resp.status, resp.read(), dict(resp.headers)
    except urllib.error.HTTPError as e:
        return e.code, e.read(), dict(e.headers)


def hget(h, name):
    for k, v in h.items():
        if k.lower() == name.lower():
            return v
    return ""


def make_fixtures(data_root):
    """Тестовые файлы: docs/openpyxl/xlwt (xlwt — необязателен, только для .xls)."""
    folder = os.path.join(data_root, FOLDER)
    os.makedirs(folder, exist_ok=True)

    import docx
    d = docx.Document()
    d.add_heading("Отчёт по насосам", 1)
    p = d.add_paragraph("Обычный абзац. ")
    r = p.add_run("Жирный текст")
    r.bold = True
    d.add_paragraph("Первый пункт", style="List Bullet")
    d.add_paragraph("Второй пункт", style="List Bullet")
    t = d.add_table(rows=2, cols=2)
    t.cell(0, 0).text = "Модель"
    t.cell(0, 1).text = "Цена"
    t.cell(1, 0).text = "НС-25"
    t.cell(1, 1).text = "12 000 ₽"
    d.add_paragraph("Опасный текст: <script>alert(1)</script> & <b>не тег</b>")
    d.save(os.path.join(folder, "отчёт.docx"))

    import openpyxl
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "Цены"
    ws["A1"] = "Товар"
    ws["B1"] = "Цена"
    ws["C1"] = "Дата"
    ws["D1"] = "Скидка"
    ws["A2"] = "Насос НС-25"
    ws["B2"] = 1234.5
    ws["B2"].number_format = "#,##0.00"
    ws["C2"] = datetime.datetime(2026, 1, 15, 10, 30)
    ws["D2"] = 0.075
    ws["D2"].number_format = "0.0%"
    ws["A3"] = True
    ws["B3"] = 0.1 + 0.2
    ws["C3"] = datetime.date(2026, 12, 31)
    ws["A4"] = "=B2*2"
    ws["A6"] = "Очень длинный текст " + "x" * 1200
    ws.merge_cells("A8:B9")
    ws["A8"] = "Объединённая ячейка"
    ws2 = wb.create_sheet("Второй лист")
    ws2["A1"] = "x"
    ws2["C3"] = 42
    wb.save(os.path.join(folder, "прайс.xlsx"))

    # «МойОфис»-книга: в patternFill вставлен <extLst> (smNativeData) — openpyxl 3.1
    # на таком styles.xml падает, облако должно перечитать книгу без <extLst>
    import zipfile
    src = os.path.join(folder, "прайс.xlsx")
    dst = os.path.join(folder, "мойофис.xlsx")
    with zipfile.ZipFile(src) as zin, zipfile.ZipFile(dst, "w", zipfile.ZIP_DEFLATED) as zout:
        for info in zin.infolist():
            data = zin.read(info.filename)
            if info.filename == "xl/styles.xml":
                data = data.replace(
                    b'<patternFill patternType="gray125"/>',
                    b'<patternFill patternType="gray125"><extLst><ext uri="smNativeData"/>'
                    b'</extLst></patternFill>')
            zout.writestr(info, data)

    wb = openpyxl.Workbook()
    ws = wb.active
    for i in range(1, 1201):
        ws.cell(row=i, column=1, value=f"строка {i}")
        ws.cell(row=i, column=2, value=i)
    wb.save(os.path.join(folder, "много.xlsx"))

    with open(os.path.join(folder, "заметки.txt"), "w", encoding="utf-8") as fh:
        fh.write("просто текст")

    have_xls = False
    try:
        import xlwt
        wb = xlwt.Workbook(encoding="utf-8")
        ws = wb.add_sheet("Старый лист")
        ws.write(0, 0, "Наименование")
        ws.write(0, 1, "Цена")
        ws.write(1, 0, "Фильтр Ф-1")
        ws.write(1, 1, 999.5)
        ws.write(1, 2, datetime.datetime(2025, 5, 20), xlwt.easyxf(num_format_str="DD.MM.YYYY"))
        ws.write_merge(3, 4, 0, 2, "Объединили")
        wb.save(os.path.join(folder, "старый.xls"))
        have_xls = True
    except Exception as exc:                       # xlwt необязателен
        print("  (xls-фикстура пропущена:", exc, ")")

    big = os.path.join(folder, "большой.docx")
    with open(big, "wb") as fh:
        fh.write(b"x" * (41 * 1024 * 1024))
    return folder, have_xls


def jdoc_html(b):
    d = json.loads(b)
    return d


def main():
    cfg = json.load(open(os.path.join(ROOT, "config.json"), encoding="utf-8"))
    folder_abs, have_xls = make_fixtures(cfg["root"])
    owner = opener(True)
    guest = opener(False)

    docx_rel = FOLDER + "/отчёт.docx"
    xlsx_rel = FOLDER + "/прайс.xlsx"
    xls_rel = FOLDER + "/старый.xls"
    big_rel = FOLDER + "/большой.docx"
    txt_rel = FOLDER + "/заметки.txt"
    many_rel = FOLDER + "/много.xlsx"

    print("\n== доступ и ошибки (/api/doc) ==")
    st, b, _ = req(guest, "/api/doc?path=" + urllib.parse.quote(docx_rel))
    check("без куки -> 401", st == 401, st)
    st, b, _ = req(owner, "/api/doc?path=" + urllib.parse.quote(FOLDER + "/нет.docx"))
    check("несуществующий -> 404", st == 404, st)
    st, b, _ = req(owner, "/api/doc?path=" + urllib.parse.quote("../секрет.docx"))
    check("выход за root -> 403", st == 403, st)
    st, b, _ = req(owner, "/api/doc?path=" + urllib.parse.quote(FOLDER))
    check("папка -> 404", st == 404, st)
    st, b, _ = req(owner, "/api/doc?path=" + urllib.parse.quote(txt_rel))
    check("txt -> 415 (не офисный)", st == 415 and "docx" in json.loads(b).get("error", ""), f"{st} {b[:120]}")
    st, b, _ = req(owner, "/api/doc?path=" + urllib.parse.quote(big_rel))
    check("файл > 40 МБ -> 413", st == 413 and "слишком большой" in json.loads(b).get("error", ""), f"{st} {b[:120]}")

    print("\n== docx ==")
    st, b, _ = req(owner, "/api/doc?path=" + urllib.parse.quote(docx_rel))
    d = json.loads(b) if st == 200 else {}
    html = d.get("html", "")
    check("200 и kind=docx", st == 200 and d.get("kind") == "docx", f"{st} {str(d)[:100]}")
    check("имя файла в ответе", d.get("name") == "отчёт.docx", d.get("name"))
    check("полноценный HTML-документ", html.startswith("<!DOCTYPE html>") and "<style>" in html)
    check("заголовок h1", "<h1>Отчёт по насосам</h1>" in html)
    check("жирный текст", "<strong>Жирный текст</strong>" in html)
    check("список ul/li", "<ul>" in html and "<li>" in html)
    check("таблица Word", "<table>" in html and "НС-25" in html and "12 000 ₽" in html)
    check("HTML из текста экранирован", "&lt;script&gt;alert(1)&lt;/script&gt;" in html and html.lower().count("<script") == 1)  # 1 — служебный мостик клавиш
    check("теги в тексте экранированы", "&lt;b&gt;не тег&lt;/b&gt;" in html)

    print("\n== xlsx ==")
    st, b, _ = req(owner, "/api/doc?path=" + urllib.parse.quote(xlsx_rel))
    d = json.loads(b) if st == 200 else {}
    html = d.get("html", "")
    check("200 и kind=sheet", st == 200 and d.get("kind") == "sheet", f"{st} {str(d)[:100]}")
    check("значения ячеек", all(x in html for x in ["Товар", "Насос НС-25", "1234.5", "42", "x"]))
    check("даты по-русски", "15.01.2026 10:30" in html and "31.12.2026" in html)
    check("процент по формату", "7.5%" in html)
    check("булево", "ИСТИНА" in html)
    check("шум float убран (0.1+0.2 -> 0.3)", ">0.3<" in html and "0.300000" not in html)
    check("длинная ячейка обрезана с …", ("x" * 980 + "…") in html and ("x" * 1100) not in html)
    check("объединённая ячейка (rowspan/colspan)", 'rowspan="2"' in html and 'colspan="2"' in html and "Объединённая ячейка" in html)
    check("два листа — вкладки", "tabbar" in html and "Второй лист" in html
          and "#sh1:checked ~ .panes .p1{display:flex}" in html)
    check("формула не показана как текст", "=B2*2" not in html)
    check("заголовки столбцов A/B/C/D", all(f"<th>{c}</th>" in html for c in "ABCD"))
    check("таблица: на телефоне не сжимается, на ПК вписывается в окно",
          "width:max-content" in html and "overflow-wrap:break-word" in html
          and "@media (min-width:641px)" in html and "min-width:64px" in html)
    check("телефон: есть автоподгонка масштаба листа (style.zoom)",
          "style.zoom" in html and "innerWidth<=640" in html)

    print("\n== xlsx с <extLst> в стилях (формат МойОфис) ==")
    import openpyxl as _ox
    broke = False
    try:
        _ox.load_workbook(os.path.join(folder_abs, "мойофис.xlsx"), read_only=True, data_only=True)
    except Exception:
        broke = True
    check("фикстура действительно ломает «чистый» openpyxl", broke)
    st, b, _ = req(owner, "/api/doc?path=" + urllib.parse.quote(FOLDER + "/мойофис.xlsx"))
    d = json.loads(b) if st == 200 else {}
    html = d.get("html", "")
    check("мойофис.xlsx -> 200, kind=sheet", st == 200 and d.get("kind") == "sheet", f"{st} {str(d)[:120]}")
    check("значения и объединения на месте", "Насос НС-25" in html and "1234.5" in html and 'rowspan="2"' in html)

    print("\n== xlsx: обрезка большого листа ==")
    st, b, _ = req(owner, "/api/doc?path=" + urllib.parse.quote(many_rel))
    d = json.loads(b) if st == 200 else {}
    html = d.get("html", "")
    check("200", st == 200, st)
    check("предупреждение об обрезке", "лист показан не полностью" in html)
    check("строка 1000 есть, 1001 нет", "строка 1000" in html and "строка 1001" not in html)

    print("\n== xls ==")
    if have_xls:
        st, b, _ = req(owner, "/api/doc?path=" + urllib.parse.quote(xls_rel))
        d = json.loads(b) if st == 200 else {}
        html = d.get("html", "")
        check("200 и kind=sheet", st == 200 and d.get("kind") == "sheet", f"{st} {str(d)[:100]}")
        check("значения .xls", "Фильтр Ф-1" in html and "999.5" in html and "20.05.2025" in html)
        check("объединение .xls", 'colspan="3"' in html and 'rowspan="2"' in html and "Объединили" in html)
    else:
        print("  (пропущено: xlwt нет)")

    print("\n== гостевая шара: папка ==")
    st, b, _ = req(owner, "/api/share", {"path": FOLDER}, "POST")
    share = json.loads(b) if st == 200 else {}
    token = share.get("token", "")
    check("ссылка на папку создана", st == 200 and token, f"{st} {share}")
    if token:
        st, b, _ = req(guest, f"/api/s/{token}/doc?p=" + urllib.parse.quote("отчёт.docx"))
        d = json.loads(b) if st == 200 else {}
        check("гостю: docx 200", st == 200 and "<h1>Отчёт по насосам</h1>" in d.get("html", ""), f"{st} {str(d)[:100]}")
        st, b, _ = req(guest, f"/api/s/{token}/doc?p=" + urllib.parse.quote("прайс.xlsx"))
        d = json.loads(b) if st == 200 else {}
        check("гостю: xlsx 200", st == 200 and "Насос НС-25" in d.get("html", ""), f"{st} {str(d)[:100]}")
        st, b, _ = req(guest, f"/api/s/{token}/doc?p=" + urllib.parse.quote("заметки.txt"))
        check("гостю: txt -> 415", st == 415, st)
        st, b, _ = req(guest, f"/api/s/{token}/doc?p=" + urllib.parse.quote("../../x.docx"))
        check("гостю: вне шары -> 403", st == 403, st)
        st, b, _ = req(guest, f"/api/s/{token}/doc")
        check("гостю: папка без файла -> 404", st == 404, st)
        req(owner, "/api/share/revoke", {"token": token}, "POST")

    print("\n== гостевая шара: одиночный документ ==")
    st, b, _ = req(owner, "/api/share", {"path": docx_rel}, "POST")
    fshare = json.loads(b) if st == 200 else {}
    ftoken = fshare.get("token", "")
    check("ссылка на файл создана", st == 200 and ftoken, f"{st} {fshare}")
    if ftoken:
        st, b, h = req(guest, f"/s/{ftoken}")
        page = b.decode("utf-8", "replace")
        check("/s/<token> -> страница просмотра (text/html)", st == 200 and "text/html" in hget(h, "content-type"), f"{st} {hget(h,'content-type')}")
        check("страница знает /api/s/…/doc", "/doc" in page and "iframe" in page)
        st, b, _ = req(guest, f"/api/s/{ftoken}/doc")
        d = json.loads(b) if st == 200 else {}
        check("одиночный docx: /doc 200 с html", st == 200 and "<h1>Отчёт по насосам</h1>" in d.get("html", ""), st)
        check("имя файла в ответе", d.get("name") == "отчёт.docx", d.get("name"))
        st, b, h = req(guest, f"/api/s/{ftoken}/download")
        check("скачивание по-прежнему работает", st == 200 and b[:2] == b"PK", f"{st} {b[:4]}")
        req(owner, "/api/share/revoke", {"token": ftoken}, "POST")
        st, b, _ = req(guest, f"/api/s/{ftoken}/doc")
        check("после отзыва -> 404", st == 404, st)

    print("\n== одиночный txt-шара не подменяется страницей ==")
    st, b, _ = req(owner, "/api/share", {"path": txt_rel}, "POST")
    tshare = json.loads(b) if st == 200 else {}
    ttoken = tshare.get("token", "")
    if ttoken:
        st, b, h = req(guest, f"/s/{ttoken}")
        check("txt отдаётся как файл (text/plain)", st == 200 and "text/plain" in hget(h, "content-type"), f"{st} {hget(h,'content-type')}")
        req(owner, "/api/share/revoke", {"token": ttoken}, "POST")

    # 41-МБ фикстура больше не нужна
    try:
        os.remove(os.path.join(folder_abs, "большой.docx"))
    except OSError:
        pass

    print(f"\nИтого: {ok} ok, {fail} fail")
    return 1 if fail else 0


if __name__ == "__main__":
    sys.exit(main())
