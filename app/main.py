"""«Облако» — личный веб-сервис файлов (аналог Google Drive).

Запуск: run.sh  (uvicorn app.main:app --host 0.0.0.0 --port 8080)
Конфигурация: config.json в корне проекта (вне git).
"""
import mimetypes
import os
import shutil
import tempfile
import time

from fastapi import Depends, FastAPI, File, HTTPException, Request, UploadFile
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse, JSONResponse, PlainTextResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel
from starlette.background import BackgroundTask

from app import (auth, config as cfg_mod, deleter, disks, indexer, office, preview,
                 ragusers, shares, smart, storage)

cfg = cfg_mod.load()
storage.ROOT = cfg["root"]
SECRET = cfg["secret"]
PW = cfg["password"]
USER = (cfg.get("user") or "").strip()   # логин для входа; пусто = только пароль
# логины RAG, которым в облаке открыт весь сервер (как владельцу)
RAG_ADMINS = {(u or "").strip().casefold()
              for u in (cfg.get("rag_admin_users") or []) if (u or "").strip()}

SESSION_DAYS = int(cfg.get("session_days", 30))
HIDE_DOT = bool(cfg.get("hide_dot", True))
INDEX = os.path.join(cfg_mod.BASE, "static", "index.html")
SHARE_INDEX = os.path.join(cfg_mod.BASE, "static", "share.html")
DOCVIEW_PAGE = os.path.join(cfg_mod.BASE, "static", "docview.html")
LOGIN_COOKIE = "cl_session"
# лог неудачных входов для fail2ban (реальный IP клиента)
AUTH_LOG = os.path.join(cfg_mod.BASE, "auth_failures.log")

# полнотекстовый индекс (PostgreSQL): схема + фоновая синхронизация при старте
indexer.init(cfg)
# публичные ссылки (PostgreSQL): схема shares
shares.init(cfg)
# «диски» для шапки UI (config.json "disks"): имена + место/тип носителя
disks.init(cfg)
# проверка здоровья дисков (SMART) через root-хелпер (config.json "smart_helper")
smart.init(cfg)
# миниатюры/предпросмотр: кэш миниатюр вне хранилища (не в git)
preview.init(cfg)
# пользователи RAG (ragstone.ru): вход по их логину/паролю, личные папки, квота, SSO
ragusers.init(cfg)

app = FastAPI(title="Облако", docs_url=None, redoc_url=None, openapi_url=None)
app.mount("/static", StaticFiles(directory=os.path.join(cfg_mod.BASE, "static")), name="static")

# ---------- поисковикам здесь нечего индексировать: хост закрыт целиком (вход по логину) ----------

@app.get("/robots.txt", include_in_schema=False)
async def robots_txt():
    return PlainTextResponse("User-agent: *\nDisallow: /\n")


@app.middleware("http")
async def noindex_header(request: Request, call_next):
    resp = await call_next(request)
    resp.headers["X-Robots-Tag"] = "noindex, nofollow"
    return resp


# ---------- ошибки: единая форма {"error": "…"} ----------

@app.exception_handler(HTTPException)
async def http_exc_handler(request: Request, exc: HTTPException):
    return JSONResponse({"error": str(exc.detail)}, status_code=exc.status_code)


@app.exception_handler(RequestValidationError)
async def validation_handler(request: Request, exc: RequestValidationError):
    return JSONResponse({"error": "Неверные данные запроса"}, status_code=400)


# ---------- авторизация ----------

# пути без сессии (гостевые ссылки): ограничение папкой пользователя к ним не применяется
GUEST_PATHS = ("/s/", "/api/s/")


def identity(request: Request) -> dict:
    """Текущая сессия: {'role': 'owner'|'user', 'uid': int}; 401, если входа нет."""
    token = request.cookies.get(LOGIN_COOKIE)
    claims = auth.parse_token(SECRET, token) if token else None
    if not claims:
        raise HTTPException(401, "Требуется вход")
    return claims


require_auth = identity      # историческое имя зависимости (используется в эндпоинтах)


def owner_only(who: dict = Depends(identity)) -> dict:
    """Функции владельца сервера (SMART, управление индексом) — только ему."""
    if who.get("role") != "owner":
        raise HTTPException(403, "Доступно только владельцу облака")
    return who


@app.middleware("http")
async def _session_scope(request: Request, call_next):
    """Изоляция на сервере: операции пользователя RAG ограничены его папкой."""
    token = request.cookies.get(LOGIN_COOKIE)
    claims = None
    if token and not request.url.path.startswith(GUEST_PATHS):
        claims = auth.parse_token(SECRET, token)
    if claims and claims.get("role") == "user":
        storage.set_prefix(ragusers.prefix_rel(claims["uid"]))
        ragusers.ensure_dir(claims["uid"])   # папка пользователя есть уже с первого листинга
    try:
        return await call_next(request)
    finally:
        storage.set_prefix("")


_login_attempts: dict[str, list[float]] = {}  # ip -> метки попыток (последняя минута)


def _client_ip(request: Request) -> str:
    """Реальный IP клиента: приложение слушает только localhost за Caddy,
    который всегда перезаписывает X-Forwarded-For адресом прямого клиента."""
    xff = request.headers.get("x-forwarded-for")
    if xff:
        return xff.split(",")[0].strip()
    return request.client.host if request.client else "?"


def _log_auth_fail(ip: str) -> None:
    try:
        with open(AUTH_LOG, "a", encoding="utf-8") as f:
            f.write(time.strftime("%Y-%m-%d %H:%M:%S") + f" AUTHFAIL {ip}\n")
    except OSError:
        pass


def _rate_limited(ip: str) -> bool:
    now = time.time()
    lst = [t for t in _login_attempts.get(ip, []) if now - t < 60]
    _login_attempts[ip] = lst
    if len(lst) >= 5:
        return True
    lst.append(now)
    return False


class LoginIn(BaseModel):
    user: str = ""
    password: str


@app.post("/api/login")
def login(body: LoginIn, request: Request):
    ip = _client_ip(request)
    if _rate_limited(ip):
        raise HTTPException(429, "Слишком много попыток — подожди минуту")
    who = None
    if auth.check_login(body.user, USER) and auth.check_password(body.password, PW):
        who = {"role": "owner", "uid": 0}          # владелец сервера
    else:
        rec = ragusers.authenticate(body.user, body.password)
        if rec:
            admin = (body.user or "").strip().casefold() in RAG_ADMINS
            who = {"role": "owner" if admin else "user", "uid": rec["uid"]}
    if not who:
        _log_auth_fail(ip)
        raise HTTPException(401, "Неверный логин или пароль")
    resp = JSONResponse({"ok": True, "admin": who["role"] == "owner"})
    resp.set_cookie(LOGIN_COOKIE,
                    auth.make_token(SECRET, SESSION_DAYS, who["role"], who["uid"]),
                    max_age=SESSION_DAYS * 86400, httponly=True,
                    samesite="lax", path="/")
    return resp


@app.post("/api/logout")
def logout():
    resp = JSONResponse({"ok": True})
    resp.delete_cookie(LOGIN_COOKIE, path="/")
    return resp


@app.get("/api/me")
def me(who: dict = Depends(identity)):
    """Кто вошёл: владелец (видит весь сервер) или пользователь RAG (своя папка + квота)."""
    admin = who.get("role") == "owner"
    uid = int(who.get("uid") or 0)
    out = {"ok": True, "admin": admin, "uid": uid,
           "user": (USER if not uid else ragusers.name(uid))}
    if not admin:
        out["quota"] = ragusers.quota_info(uid)
    return out


# ---------- переход из кабинета RAG («☁️ Мои файлы») ----------

@app.get("/sso")
def sso(t: str = ""):
    """Одноразовый SSO-токен от ragstone.ru → сессия облака → сразу в свою папку."""
    who = ragusers.check_sso(t)
    if not who:
        return RedirectResponse("/?sso=fail", status_code=302)
    resp = RedirectResponse("/", status_code=302)
    resp.set_cookie(LOGIN_COOKIE,
                    auth.make_token(SECRET, SESSION_DAYS, "user", who["uid"]),
                    max_age=SESSION_DAYS * 86400, httponly=True,
                    samesite="lax", path="/")
    return resp


# ---------- файлы ----------

class PathBody(BaseModel):
    path: str


class RenameBody(BaseModel):
    path: str
    name: str


class MoveBody(BaseModel):
    path: str
    dest: str


class MkdirBody(BaseModel):
    path: str
    name: str


class TextSaveBody(BaseModel):
    path: str
    text: str


# какие файлы правим в облаке (кнопка «✎ Изменить» рядом со «Скачать»)
EDIT_EXTS = {"txt"}


@app.get("/")
def index():
    return FileResponse(INDEX, media_type="text/html")


@app.get("/api/list")
def api_list(path: str = "", who: dict = Depends(identity)):
    d = storage.safe(path)
    if not os.path.isdir(d):
        raise HTTPException(404, "Папка не найдена")
    rel = storage.rel_of(d)
    # «Мои файлы» открыли — заодно просим RAG сверить папку БЗ с user_documents:
    # правки файлов в обход облака (диск Z:, scp) подхватываются без ручных действий.
    ragusers.notify_kb(ragusers.uid_of_rel(rel), "открытие «Моих файлов»", throttle=60)
    # сверка этой папки с поисковым индексом: файлы, изменённые в обход облака,
    # попадают в поиск без ручного «⟳ Индекс» (в фоне, листинг не задерживается)
    indexer.refresh_dir_async(rel)
    return {"path": rel, "items": storage.list_dir(d, hide_dot=HIDE_DOT)}


@app.get("/api/file")
def api_file(path: str, _=Depends(require_auth)):
    p = storage.safe(path)
    if not os.path.isfile(p):
        raise HTTPException(404, "Файл не найден")
    media = mimetypes.guess_type(p)[0] or "application/octet-stream"
    return FileResponse(p, media_type=media, filename=os.path.basename(p),
                        content_disposition_type="inline")


@app.get("/api/thumb")
def api_thumb(path: str, w: int = preview.DEFAULT_W, _=Depends(require_auth)):
    """Миниатюра изображения (jpeg, из дискового кэша) — для галереи."""
    p = storage.safe(path)
    if not os.path.isfile(p):
        raise HTTPException(404, "Файл не найден")
    t = preview.thumb(p, w)
    if not t:
        raise HTTPException(415, "Миниатюра недоступна")
    return FileResponse(t, media_type="image/jpeg",
                        headers={"Cache-Control": "private, max-age=604800"})


@app.get("/api/text")
def api_text(path: str, _=Depends(require_auth)):
    """Текст файла для предпросмотра (utf-8, при неудаче cp1251; длинное обрезается)."""
    p = storage.safe(path)
    if not os.path.isfile(p):
        raise HTTPException(404, "Файл не найден")
    try:
        return preview.read_text(p)
    except ValueError as exc:
        raise HTTPException(413, str(exc))
    except OSError:
        raise HTTPException(400, "Не удалось прочитать файл")


@app.get("/api/doc")
def api_doc(path: str, _=Depends(require_auth)):
    """HTML-предпросмотр офисных документов (.docx, .xlsx/.xlsm, .xls) — окно просмотра.

    Рендер серверный (app.office): docx -> mammoth, xlsx -> openpyxl, xls -> xlrd.
    """
    p = storage.safe(path)
    if not os.path.isfile(p):
        raise HTTPException(404, "Файл не найден")
    try:
        return office.render(p)
    except office.OfficeError as exc:
        raise HTTPException(exc.status, str(exc))


@app.post("/api/save_text")
def api_save_text(body: TextSaveBody, who: dict = Depends(identity)):
    """Сохранить отредактированный текст файла (.txt) — «✎ Изменить» в окошке просмотра.

    Только под сессией: у гостевой ссылки (/api/s/…) ручки записи нет вовсе, поэтому
    расшаренный файл править нельзя. Кодировка/перевод строки исходника сохраняются
    (см. preview.save_text). Права — как у всего облака: storage.safe() не пускает
    за пределы хранилища и за папку пользователя RAG.
    """
    p = storage.safe(body.path)
    if os.path.islink(p):
        raise HTTPException(400, "Символические ссылки не редактируются")
    if not os.path.isfile(p):
        raise HTTPException(404, "Файл не найден")
    if preview.ext_of(p) not in EDIT_EXTS:
        raise HTTPException(415, "Редактирование поддерживается только для .txt")
    uid = 0 if who.get("role") == "owner" else int(who.get("uid") or 0)
    limit = ragusers.quota() if uid else 0
    if limit:
        delta = len(body.text.encode("utf-8")) - os.path.getsize(p)
        if delta > 0 and ragusers.usage(uid) + delta > limit:
            raise HTTPException(413, "Не хватает места: правка не помещается в квоту")
    try:
        res = preview.save_text(p, body.text)
    except ValueError as exc:
        raise HTTPException(413, str(exc))
    except OSError:
        raise HTTPException(400, "Не удалось сохранить файл")
    rel = storage.rel_of(p)
    indexer.index_path(rel)             # поиск видит новый текст сразу
    # правка в папке базы знаний ragstone — RAG перечитает документ
    ragusers.notify_kb(ragusers.uid_of_rel(rel), "правка файла в облаке")
    return {"ok": True, **res}


def _zip_dir(abs_dir: str):
    """Папка -> временный zip. Возвращает (zpath, filename_zip, cleanup_fn)."""
    tmp = tempfile.mkdtemp(prefix="cloud_zip_")
    base = os.path.basename(abs_dir.rstrip(os.sep)) or "cloud"
    zpath = shutil.make_archive(os.path.join(tmp, base), "zip",
                                root_dir=os.path.dirname(abs_dir),
                                base_dir=os.path.basename(abs_dir))

    def _cleanup():
        try:
            os.remove(zpath)
            os.rmdir(tmp)
        except OSError:
            pass

    return zpath, f"{base}.zip", _cleanup


def _shares_hook(fn, *args):
    """Хуки shares (переименование/удаление) не должны ронять запрос."""
    try:
        fn(*args)
    except Exception as e:
        print("shares hook:", type(e).__name__, e, flush=True)


def _size_h(n: int) -> str:
    """Байты -> «1,2 ГБ» (для сообщений о квоте)."""
    val = float(n or 0)
    for unit in ("Б", "КБ", "МБ", "ГБ", "ТБ"):
        if val < 1024 or unit == "ТБ":
            return (f"{val:.0f} {unit}" if unit == "Б" else f"{val:.1f} {unit}").replace(".", ",")
        val /= 1024
    return f"{val:.1f} ТБ"


@app.get("/api/download")
def api_download(path: str, _=Depends(require_auth)):
    p = storage.safe(path)
    if os.path.isfile(p):
        media = mimetypes.guess_type(p)[0] or "application/octet-stream"
        return FileResponse(p, media_type=media, filename=os.path.basename(p),
                            content_disposition_type="attachment")
    if os.path.isdir(p):
        zpath, zname, cleanup = _zip_dir(p)
        return FileResponse(zpath, media_type="application/zip", filename=zname,
                            content_disposition_type="attachment",
                            background=BackgroundTask(cleanup))
    raise HTTPException(404, "Не найдено")


@app.post("/api/upload")
async def api_upload(path: str = "", overwrite: bool = False,
                     files: list[UploadFile] = File(...),
                     who: dict = Depends(identity)):
    """Загрузка файлов. Одинаковое имя = обновление файла (overwrite=1), иначе 409.

    Раньше на совпадение имени создавалась копия «имя (1).ext» — для прайсов и
    документов базы знаний это давало два разных документа. Теперь UI спрашивает
    «заменить?» и повторяет запрос с overwrite=1: файл перезаписывается по месту,
    RAG видит изменение содержимого (размер+mtime) и переиндексирует базу знаний.
    """
    d = storage.safe(path)
    if not os.path.isdir(d):
        raise HTTPException(404, "Папка не найдена")
    uid = 0 if who.get("role") == "owner" else int(who.get("uid") or 0)
    limit = ragusers.quota() if uid else 0
    if limit:
        incoming = sum(int(getattr(up, "size", 0) or 0) for up in files)
        used = ragusers.usage(uid)
        if used + incoming > limit:
            raise HTTPException(413, "Не хватает места: занято " + _size_h(used) +
                                " из " + _size_h(limit) + " — освободи файлы в облаке")
    # сначала план: какие имена уже заняты (нужно подтверждение замены)
    plan: list[tuple] = []          # (upload, путь, замена)
    conflicts: list[str] = []
    for up in files:
        name = os.path.basename((up.filename or "").replace("\\", "/"))
        if not name or name in (".", ".."):
            continue
        target = os.path.join(d, name)
        if not storage.is_within(target):
            continue                # защита от хитрых имён
        if os.path.lexists(target):
            if not overwrite:
                conflicts.append(name)
                continue
            plan.append((up, target, True))
        else:
            plan.append((up, os.path.join(d, storage.unique_name(d, name)), False))
    if conflicts:
        raise HTTPException(409, "Уже есть файл с таким именем: " + ", ".join(conflicts[:3]) +
                            (" и др." if len(conflicts) > 3 else "") + " — заменить?")
    written: list[str] = []
    replaced = 0
    for up, target, is_repl in plan:
        with open(target, "wb") as fh:
            while chunk := await up.read(1 << 20):
                fh.write(chunk)
        written.append(target)
        replaced += 1 if is_repl else 0
    if limit:                      # фактическая сверка: квота не превышается даже при пакетной заливке
        used = ragusers.usage(uid)
        if used > limit:
            for p_ in written:
                try:
                    os.remove(p_)
                except OSError:
                    pass
            raise HTTPException(413, "Не хватает места: лимит " + _size_h(limit) +
                                " на пользователя — файлы не загружены")
    for target in written:
        indexer.index_path(storage.rel_of(target))
    # файлы легли в папку базы знаний ragstone — регистрируем документы и переиндексируем
    for kb_uid in {ragusers.uid_of_rel(storage.rel_of(t)) for t in written}:
        ragusers.notify_kb(kb_uid, "загрузка из облака" if not replaced else "обновление файла в облаке")
    return {"ok": True, "uploaded": len(written), "replaced": replaced}


@app.post("/api/folder")
def api_mkdir(body: MkdirBody, _=Depends(require_auth)):
    parent = storage.safe(body.path)
    name = storage.validate_name(body.name)
    if not os.path.isdir(parent):
        raise HTTPException(404, "Папка не найдена")
    target = os.path.join(parent, name)
    if os.path.exists(target):
        raise HTTPException(409, "Уже существует")
    os.mkdir(target)
    indexer.index_dir(storage.rel_of(target))
    return {"ok": True}


@app.post("/api/rename")
def api_rename(body: RenameBody, _=Depends(require_auth)):
    src = storage.safe(body.path)
    name = storage.validate_name(body.name)
    if not os.path.exists(src):
        raise HTTPException(404, "Не найдено")
    dst = os.path.join(os.path.dirname(src), name)
    if not storage.is_within(dst):
        raise HTTPException(403, "Недопустимое имя")
    if os.path.exists(dst):
        raise HTTPException(409, "Уже существует")
    old_rel = storage.rel_of(src)
    os.rename(src, dst)
    new_rel = storage.rel_of(dst)
    indexer.rename_path(old_rel, new_rel)
    _shares_hook(shares.rename_path, old_rel, new_rel)
    for uid in {ragusers.uid_of_rel(old_rel), ragusers.uid_of_rel(new_rel)}:
        ragusers.notify_kb(uid, "переименование в облаке")
    return {"ok": True}


@app.post("/api/move")
def api_move(body: MoveBody, _=Depends(require_auth)):
    src = storage.safe(body.path)
    dst_dir = storage.safe(body.dest)
    if not os.path.exists(src):
        raise HTTPException(404, "Не найдено")
    if not os.path.isdir(dst_dir):
        raise HTTPException(400, "Назначение — не папка")
    src_r = os.path.realpath(src)
    if os.path.realpath(dst_dir).startswith(src_r.rstrip(os.sep) + os.sep):
        raise HTTPException(400, "Нельзя переместить папку в саму себя")
    dst = os.path.join(dst_dir, os.path.basename(src))
    if os.path.exists(dst):
        raise HTTPException(409, "В папке назначения уже есть такое имя")
    old_rel = storage.rel_of(src)
    shutil.move(src, dst)
    new_rel = storage.rel_of(dst)
    indexer.rename_path(old_rel, new_rel)
    _shares_hook(shares.rename_path, old_rel, new_rel)
    for uid in {ragusers.uid_of_rel(old_rel), ragusers.uid_of_rel(new_rel)}:
        ragusers.notify_kb(uid, "перенос в облаке")
    return {"ok": True}


@app.post("/api/delete")
def api_delete(body: PathBody, _=Depends(require_auth)):
    """Запускает удаление в фоне (не ждёт его): UI следит за /api/delete/status."""
    p = storage.safe(body.path)
    if storage.is_root(p):
        raise HTTPException(403, "Нельзя удалить корень")
    if not (os.path.isdir(p) or os.path.isfile(p) or os.path.islink(p)):
        raise HTTPException(404, "Не найдено")
    try:
        job = deleter.start(storage.rel_of(p), p, on_finish=_delete_finished)
    except deleter.Busy as exc:
        raise HTTPException(409, str(exc))
    return {"ok": True, "job": job.snapshot()}


def _delete_finished(job) -> None:
    """Хвосты после удаления: индекс поиска и общие ссылки (в рабочем потоке)."""
    if job.phase == "done" and not job.errors:
        indexer.delete_path(job.rel)
        _shares_hook(shares.delete_path, job.rel)
    elif job.done_files or job.done_dirs:
        indexer.sync_start()        # удалено частично (отмена/ошибки) — сверим индекс с диском
    # удаление в папке базы знаний ragstone: снять документы с учёта и переиндексировать
    if job.done_files or job.done_dirs:
        ragusers.notify_kb(ragusers.uid_of_rel(job.rel), "удаление в облаке")


@app.get("/api/delete/status")
def api_delete_status(who: dict = Depends(identity)):
    """Прогресс удаления: всего МБ/файлов, удалено, скорость, остаток; либо последний результат."""
    st = deleter.status()
    if who.get("role") != "owner":
        job = st.get("job") or {}
        rel = str(job.get("rel") or "")
        pre = ragusers.prefix_rel(int(who.get("uid") or 0))
        if rel and not (rel == pre or rel.startswith(pre + "/")):
            return {"active": False, "job": None}   # чужая операция пользователю не видна
    return st


@app.post("/api/delete/cancel")
def api_delete_cancel(who: dict = Depends(identity)):
    """Отменить текущее удаление (останавливается перед следующим файлом)."""
    if who.get("role") != "owner":
        job = (deleter.status().get("job") or {})
        rel = str(job.get("rel") or "")
        pre = ragusers.prefix_rel(int(who.get("uid") or 0))
        if rel and not (rel == pre or rel.startswith(pre + "/")):
            raise HTTPException(403, "Это удаление запустил не ты")
    return {"ok": True, "cancelled": deleter.cancel()}


# ---------- поиск (имена + содержимое через ripgrep) ----------

# ---------- поиск (PostgreSQL: содержимое + имя) ----------

@app.get("/api/search")
def api_search(q: str, path: str = "", _=Depends(require_auth)):
    q = q.strip()
    if not q:
        raise HTTPException(400, "Пустой запрос")
    if len(q) > 200:
        raise HTTPException(400, "Слишком длинный запрос")
    start = storage.safe(path)
    if not os.path.isdir(start):
        raise HTTPException(404, "Папка не найдена")
    if not indexer.ENABLED:
        raise HTTPException(500, "Индекс не настроен: в config.json нет раздела db")

    scope = storage.rel_of(start)
    if indexer.count() == 0:
        st = indexer.status()
        if not st["running"]:
            indexer.sync_start()
        return {"path": scope, "q": q, "items": [],
                "note": "Индекс пуст — запущено первичное индексирование, "
                        "повтори поиск через минуту"}
    items = indexer.search(q, scope_rel=scope)
    resp = {"path": scope, "q": q, "items": items}
    st = indexer.status()
    if st["running"]:
        resp["note"] = f"Индекс обновляется ({st['done']}/{st['total']}) — возможна неполнота"
    return resp


@app.get("/api/index")
def api_index(who: dict = Depends(identity)):
    st = indexer.status()
    return {"enabled": indexer.ENABLED, "files": indexer.count(),
            "running": st["running"], "phase": st["phase"],
            "done": st["done"], "total": st["total"],
            "last_sync": st["last_sync"], "errors": st["errors"],
            "admin": who.get("role") == "owner"}


@app.post("/api/index/sync")
def api_index_sync(_=Depends(owner_only)):
    started = indexer.sync_start()
    return {"ok": True, "started": started}


@app.get("/api/disks")
def api_disks(who: dict = Depends(identity)):
    """Владельцу — диски сервера; пользователю RAG — одна папка с его квотой."""
    if who.get("role") != "owner":
        return {"disks": [ragusers.disk_info(int(who.get("uid") or 0))]}
    return {"disks": disks.stats()}


# ---------- проверка дисков (SMART) ----------

class SmartTestBody(BaseModel):
    dev: str


@app.get("/api/smart")
def api_smart(_=Depends(owner_only)):
    """Здоровье физических дисков сервера: SMART + последний self-test."""
    return smart.check()


@app.post("/api/smart/test")
def api_smart_test(body: SmartTestBody, _=Depends(owner_only)):
    """Короткий self-test диска (прогресс — в /api/smart)."""
    return smart.start_test(body.dev)


# ---------- общие ссылки: управление (владелец) ----------

class ShareBody(BaseModel):
    path: str


class RevokeBody(BaseModel):
    token: str


@app.get("/api/share")
def api_share_by_path(path: str = "", _=Depends(identity)):
    """Ссылки на конкретный объект (для диалога у строки)."""
    p = storage.safe(path)        # 403, если путь вне своей папки (пользователь RAG)
    links = shares.list_by_rel(storage.rel_of(p))
    return {"links": [dict(l, url="/s/" + l["token"]) for l in links]}


@app.post("/api/share")
def api_share_create(body: ShareBody, _=Depends(identity)):
    p = storage.safe(body.path)
    if not os.path.exists(p):
        raise HTTPException(404, "Не найдено")
    rec = shares.create(storage.rel_of(p))
    return {"ok": True, **rec, "url": "/s/" + rec["token"]}


@app.post("/api/share/revoke")
def api_share_revoke(body: RevokeBody, who: dict = Depends(identity)):
    if who.get("role") != "owner":          # пользователь снимает только свои ссылки
        rel = shares.norm(shares.rel_of(body.token))
        pre = ragusers.prefix_rel(int(who.get("uid") or 0))
        if not (rel == pre or rel.startswith(pre + "/")):
            raise HTTPException(403, "Ссылка не из твоей папки")
    removed = shares.remove(body.token)
    return {"ok": True, "removed": removed}


@app.get("/api/shares")
def api_shares_all(who: dict = Depends(identity)):
    """Все активные ссылки (+ тип/размер/время объекта, если он жив)."""
    out = []
    pre = "" if who.get("role") == "owner" else ragusers.prefix_rel(int(who.get("uid") or 0))
    for r in shares.all_():
        if pre and not (r["rel"] == pre or r["rel"].startswith(pre + "/")):
            continue                        # пользователю видны только его ссылки
        item = {"token": r["token"], "rel": r["rel"],
                "created": r["created"], "url": "/s/" + r["token"]}
        try:
            p = storage.safe(r["rel"])
            if os.path.isdir(p):
                st = os.stat(p)
                item.update(type="dir", name=os.path.basename(p.rstrip(os.sep)) or "Облако",
                            size=None, mtime=int(st.st_mtime))
            elif os.path.isfile(p):
                st = os.stat(p)
                item.update(type="file", name=os.path.basename(p),
                            size=st.st_size, mtime=int(st.st_mtime))
            else:
                item["type"] = "missing"
        except Exception:
            item["type"] = "missing"
        out.append(item)
    return {"shares": out}


# ---------- общие ссылки: публичный просмотр (без авторизации) ----------

def _guest(token: str, p: str):
    """(abs_share, abs_target, p_norm): корень шары и запрошенная цель внутри неё.
    404 — ссылки нет; 403 — попытка выйти за пределы шары."""
    rel = shares.rel_of(token)          # 404, если ссылка отозвана
    share = storage.safe(rel)           # внутри хранилища (реальный путь)
    if not os.path.lexists(share):
        raise HTTPException(404, "Ссылка недействительна или удалена")
    if not os.path.isdir(share):
        # расшарен файл — вложенных путей у него нет
        if (p or "").strip("/"):
            raise HTTPException(403, "У файла нет вложенных путей")
        return share, share, ""
    pn = (p or "").strip("/")
    if not pn:
        return share, share, ""
    target = os.path.realpath(os.path.join(share, *pn.split("/")))
    if target != share and not target.startswith(share.rstrip(os.sep) + os.sep):
        raise HTTPException(403, "Вне области общего доступа")
    return share, target, pn


@app.get("/s/{token}")
def s_share_page(token: str):
    """Ссылка: файл открывается сразу (inline), папка — страница просмотра."""
    share, _, _ = _guest(token, "")
    if os.path.isfile(share) and office.is_office(os.path.basename(share)):
        # одиночный документ Word/Excel: вместо «скачать» — страница просмотра
        return FileResponse(DOCVIEW_PAGE, media_type="text/html")
    if os.path.isfile(share):
        media = mimetypes.guess_type(share)[0] or "application/octet-stream"
        return FileResponse(share, media_type=media,
                            filename=os.path.basename(share),
                            content_disposition_type="inline")
    return FileResponse(SHARE_INDEX, media_type="text/html")


@app.get("/api/s/{token}/list")
def s_share_list(token: str, p: str = ""):
    """Содержимое папки внутри шары. Пути элементов — относительно шары."""
    share, target, pn = _guest(token, p)
    if not os.path.isdir(target):
        raise HTTPException(404, "Папка не найдена")
    share_rel = shares.rel_of(token)
    if not share_rel:
        share_rel = ""  # расшарен корень
    out = []
    for it in storage.list_dir(target, hide_dot=HIDE_DOT):
        try:
            a = storage.safe(it["rel"])  # реальный путь (внутри хранилища)
        except HTTPException:
            continue
        if a != share and not a.startswith(share.rstrip(os.sep) + os.sep):
            continue  # symlink наружу области доступа — гостю не показываем
        nrel = it["rel"].replace("\\", "/")
        g = nrel[len(share_rel) + 1:] if share_rel else nrel
        out.append({"name": it["name"], "type": it["type"],
                    "size": it["size"], "mtime": it["mtime"], "rel": g})
    name = os.path.basename(share.rstrip(os.sep)) or "Облако"
    return {"name": name, "path": pn, "items": out}


@app.get("/api/s/{token}/file")
def s_share_file(token: str, p: str = ""):
    """Просмотр файла внутри шары (inline)."""
    _, target, _ = _guest(token, p)
    if not os.path.isfile(target):
        raise HTTPException(404, "Файл не найден")
    media = mimetypes.guess_type(target)[0] or "application/octet-stream"
    return FileResponse(target, media_type=media,
                        filename=os.path.basename(target),
                        content_disposition_type="inline")


@app.get("/api/s/{token}/thumb")
def s_share_thumb(token: str, p: str = "", w: int = preview.DEFAULT_W):
    """Миниатюра изображения внутри шары (галерея гостя)."""
    _, target, _ = _guest(token, p)
    if not os.path.isfile(target):
        raise HTTPException(404, "Файл не найден")
    t = preview.thumb(target, w)
    if not t:
        raise HTTPException(415, "Миниатюра недоступна")
    return FileResponse(t, media_type="image/jpeg",
                        headers={"Cache-Control": "private, max-age=604800"})


@app.get("/api/s/{token}/text")
def s_share_text(token: str, p: str = ""):
    """Текст файла внутри шары (предпросмотр)."""
    _, target, _ = _guest(token, p)
    if not os.path.isfile(target):
        raise HTTPException(404, "Файл не найден")
    try:
        return preview.read_text(target)
    except ValueError as exc:
        raise HTTPException(413, str(exc))
    except OSError:
        raise HTTPException(400, "Не удалось прочитать файл")


@app.get("/api/s/{token}/doc")
def s_share_doc(token: str, p: str = ""):
    """HTML-предпросмотр офисного документа внутри шары (окно просмотра у гостя)."""
    _, target, _ = _guest(token, p)
    if not os.path.isfile(target):
        raise HTTPException(404, "Файл не найден")
    try:
        return office.render(target)
    except office.OfficeError as exc:
        raise HTTPException(exc.status, str(exc))


@app.get("/api/s/{token}/download")
def s_share_download(token: str, p: str = ""):
    """Скачивание: файл как есть, папка — zip-архивом."""
    _, target, _ = _guest(token, p)
    if os.path.isfile(target):
        media = mimetypes.guess_type(target)[0] or "application/octet-stream"
        return FileResponse(target, media_type=media,
                            filename=os.path.basename(target),
                            content_disposition_type="attachment")
    if os.path.isdir(target):
        zpath, zname, cleanup = _zip_dir(target)
        return FileResponse(zpath, media_type="application/zip", filename=zname,
                            content_disposition_type="attachment",
                            background=BackgroundTask(cleanup))
    raise HTTPException(404, "Не найдено")
