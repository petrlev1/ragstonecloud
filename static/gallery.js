/* Галерея (сетка миниатюр) и окно просмотра файлов — общий модуль для index.html и share.html.

   Gal.grid(box, items, opt)              — нарисовать сетку карточек в контейнере
   Gal.open(files, index, opt)            — открыть окно просмотра (files — только файлы,
                                            index — позиция выбранного; стрелки ←/→ листают)
   Gal.close()                            — закрыть окно
   Gal.kind(name) -> "image"|"video"|"audio"|"pdf"|"text"|"doc"|"sheet"|null
   Gal.isOpen() -> bool

   opt: { fileUrl(rel), dlUrl(rel), textUrl(rel), docUrl(rel)|null, thumbUrl(rel)|null,
          iconOf(name, isDir), fmtSize(n), fmtDate(ts), onOpen(item), onShare(item),
          saveText(rel, text) -> Promise<{ok, d}>, onSaved(item) }

   Офисные документы (.docx / .xlsx / .xlsm / .xls): docUrl(rel) -> {html} — серверный
   HTML-рендер (app/office.py), показывается в <iframe sandbox> (скрипты изолированы).

   Правка .txt: если передан saveText, рядом со «Скачать» появляется «✎ Изменить».
   Гостевая страница (share.html) saveText не передаёт — там кнопки нет и серверной
   ручки записи тоже нет: расшаренный файл править нельзя.

   Рендер только через textContent/createElement (XSS-безопасно), без innerHTML. */
window.Gal = (function(){
  "use strict";

  const EX = {
    image: ["jpg","jpeg","jfif","png","gif","webp","bmp","svg","avif","heic","heif","ico","tif","tiff"],
    video: ["mp4","m4v","webm","mov","mkv","avi","ogv"],
    audio: ["mp3","wav","oga","ogg","flac","m4a","aac","opus"],
    pdf:   ["pdf"],
    doc:   ["docx"],                       /* Word: серверный рендер в HTML (mammoth) */
    sheet: ["xlsx","xlsm","xls"],          /* Excel: серверный рендер в HTML-таблицу */
    text:  ["txt","text","md","markdown","log","json","jsonl","js","mjs","cjs","ts","tsx","jsx","css","scss",
            "html","htm","xml","yml","yaml","toml","ini","cfg","conf","env","properties","py","rb","php","c",
            "h","cpp","hpp","cc","cs","java","kt","go","rs","sh","bash","zsh","bat","cmd","ps1","sql","csv",
            "tsv","tex","srt","vtt","gitignore","gitattributes","dockerfile","makefile","patch","diff","pl",
            "lua","swift","r","vue","svelte","gradle","lock"]
  };

  function ext(name){
    const m = /\.([^./\\]+)$/.exec(name || "");
    return m ? m[1].toLowerCase() : "";
  }
  function kind(name){
    const e = ext(name);
    for (const k in EX) if (EX[k].indexOf(e) >= 0) return k;
    return null;
  }
  function el(tag, cls, text){
    const n = document.createElement(tag);
    if (cls) n.className = cls;
    if (text != null) n.textContent = text;
    return n;
  }

  /* ================= галерея ================= */

  function grid(box, items, opt){
    box.textContent = "";
    for (const it of items) box.appendChild(card(it, opt));
  }

  function card(it, opt){
    const c = el("div", "gcard");
    const thumb = el("div", "gthumb");
    if (it.type === "dir"){
      thumb.appendChild(el("span", "gico", "📁"));
    } else {
      const k = kind(it.name);
      if (k === "image"){
        const img = document.createElement("img");
        img.loading = "lazy";
        img.decoding = "async";
        img.alt = it.name;
        const t = opt.thumbUrl ? opt.thumbUrl(it.rel) : null;
        img.src = t || opt.fileUrl(it.rel);
        img.onerror = () => {                       // нет миниатюры — иконка вместо битой картинки
          img.remove();
          thumb.appendChild(el("span", "gico", opt.iconOf(it.name, false)));
        };
        thumb.appendChild(img);
      } else {
        thumb.appendChild(el("span", "gico", opt.iconOf ? opt.iconOf(it.name, false) : "📄"));
        if (k === "video") thumb.appendChild(el("span", "gbadge", "▶"));
        else if (k === "audio") thumb.appendChild(el("span", "gbadge", "♪"));
      }
    }
    c.appendChild(thumb);

    const cap = el("div", "gcap");
    const nm = el("span", "gnm", it.name);
    nm.title = it.name;
    cap.appendChild(nm);
    c.appendChild(cap);
    const sub = it.type === "dir" ? "папка"
      : [(opt.fmtSize ? opt.fmtSize(it.size) : ""), (it.mtime && opt.fmtDate ? opt.fmtDate(it.mtime) : "")]
          .filter(Boolean).join(" · ");
    const crumbs = opt.crumbsOf ? opt.crumbsOf(it) : null;
    if (crumbs && crumbs.length){
      /* результат поиска: вместо размера/даты — кликабельный путь до папки */
      const line = el("div", "gsub gsub-crumbs");
      line.appendChild(el("span", null, "…/"));
      crumbs.forEach((seg, i) => {
        const a = el("a", null, seg.label);
        a.href = seg.href || "#";
        a.title = "Открыть папку: " + seg.path + " (Ctrl/Cmd-клик — в новой вкладке)";
        a.onclick = e => {
          if (e.ctrlKey || e.metaKey || e.shiftKey || e.button !== 0) return;   // пусть откроет браузер
          e.preventDefault(); e.stopPropagation();
          if (opt.onOpenPath) opt.onOpenPath(seg.path);
        };
        line.appendChild(a);
        if (i < crumbs.length - 1) line.appendChild(el("span", "sep", "›"));
      });
      c.appendChild(line);
    } else {
      c.appendChild(el("div", "gsub", sub));
    }

    c.title = it.name;
    c.tabIndex = 0;
    c.dataset.rel = String(it.rel || "").replace(/\\/g, "/");
    c.onclick = e => {
      /* папку можно открыть в новой вкладке (Ctrl/Cmd-клик) — если страница это умеет */
      if (it.type === "dir" && (e.ctrlKey || e.metaKey) && opt.onOpenWindow){ opt.onOpenWindow(it); return; }
      opt.onOpen(it);
    };
    c.onkeydown = e => { if (e.key === "Enter" || e.key === " "){ e.preventDefault(); opt.onOpen(it); } };
    return c;
  }

  /* ================= окно просмотра ================= */

  let LB = null;                      // {files, i, opt, refs}

  function isOpen(){ return !!LB; }

  function open(files, index, opt){
    close();
    if (!files || !files.length) return;
    index = Math.max(0, Math.min(index | 0, files.length - 1));
    LB = { files: files, i: index, opt: opt, refs: {} };
    build();
    document.body.classList.add("lb-open");
    document.addEventListener("keydown", onKey, true);
    show(index);
  }

  function close(){
    if (!LB) return;
    if (LB.edit){
      if (LB.edit.dirty && !window.confirm("Изменения не сохранены. Закрыть без сохранения?")) return;
      LB.edit = null;
    }
    stopMedia(LB.refs.stage);
    if (LB.refs.root && LB.refs.root.parentNode) LB.refs.root.parentNode.removeChild(LB.refs.root);
    document.removeEventListener("keydown", onKey, true);
    document.body.classList.remove("lb-open");
    LB = null;
  }

  function build(){
    const opt = LB.opt, r = LB.refs;
    const root = el("div", "lb");
    r.root = root;

    const head = el("div", "lbhead");
    const txt = el("div", "lbtxt");
    r.title = el("div", "lbtitle");
    r.meta = el("div", "lbmeta");
    r.cnt = el("span", "lbcnt");
    txt.appendChild(r.title);
    txt.appendChild(r.meta);
    head.appendChild(txt);

    const btns = el("div", "lbbtns");
    r.up = el("a", "lbbtn", "⬇ Скачать");
    r.up.title = "Скачать файл на устройство";
    btns.appendChild(r.up);
    r.edit = el("button", "lbbtn", "✎ Изменить");
    r.edit.type = "button";
    r.edit.title = "Редактировать текст файла";
    r.edit.style.display = "none";          // показываем только для .txt (и только под сессией)
    r.edit.onclick = () => { if (!LB.edit && LB.textInfo) startEdit(LB.files[LB.i], LB.textInfo); };
    btns.appendChild(r.edit);
    r.tab = el("a", "lbbtn", "⤢");
    r.tab.target = "_blank";
    r.tab.rel = "noopener";
    r.tab.title = "Открыть в новой вкладке";
    btns.appendChild(r.tab);
    if (opt.onShare){
      const sh = el("button", "lbbtn", "🔗 Поделиться");
      sh.type = "button";
      sh.title = "Общая ссылка — просмотр без входа";
      sh.onclick = () => opt.onShare(LB.files[LB.i]);
      btns.appendChild(sh);
    }
    const x = el("button", "lbbtn", "✕");
    x.type = "button";
    x.title = "Закрыть (Esc)";
    x.onclick = close;
    btns.appendChild(x);
    head.appendChild(btns);
    root.appendChild(head);

    const stage = el("div", "lbstage");
    r.stage = stage;
    r.prev = el("button", "lbnav prev", "‹");
    r.prev.type = "button";
    r.prev.title = "Предыдущий файл (←)";
    r.prev.onclick = () => show(LB.i - 1);
    r.next = el("button", "lbnav next", "›");
    r.next.type = "button";
    r.next.title = "Следующий файл (→)";
    r.next.onclick = () => show(LB.i + 1);
    stage.appendChild(r.prev);
    stage.appendChild(r.next);
    stage.onclick = e => { if (e.target === stage) close(); };   // клик по фону — закрыть
    root.appendChild(stage);

    let tx = 0, ty = 0, tt = 0;
    stage.addEventListener("touchstart", e => {
      const t = e.changedTouches[0]; tx = t.clientX; ty = t.clientY; tt = Date.now();
    }, { passive: true });
    stage.addEventListener("touchend", e => {
      const t = e.changedTouches[0], dx = t.clientX - tx, dy = t.clientY - ty;
      if (Date.now() - tt < 800 && Math.abs(dx) > 60 && Math.abs(dy) < 90) show(LB.i + (dx < 0 ? 1 : -1));
    }, { passive: true });

    r.hint = el("div", "lbhint");
    root.appendChild(r.hint);

    document.body.appendChild(root);
  }

  function stopMedia(stage){
    if (!stage) return;
    for (const m of stage.querySelectorAll("video,audio")){
      try { m.pause(); m.removeAttribute("src"); m.load(); } catch (e) {}
    }
  }

  function preload(i){
    const f = LB && LB.files[i];
    if (!f || kind(f.name) !== "image") return;
    const im = new Image();
    im.src = LB.opt.fileUrl(f.rel);
  }

  /* ---------- «размер · дата · N из M» (после правки показываем свежие) ---------- */

  function refreshMeta(it){
    const r = LB.refs, opt = LB.opt;
    r.meta.textContent = "";
    const info = [opt.fmtSize ? opt.fmtSize(it.size) : "",
                  it.mtime && opt.fmtDate ? opt.fmtDate(it.mtime) : ""].filter(Boolean).join(" · ");
    if (info) r.meta.appendChild(document.createTextNode(info + " · "));
    r.cnt.textContent = (LB.i + 1) + " из " + LB.files.length;
    r.meta.appendChild(r.cnt);
  }

  /* ---------- правка .txt прямо в окне просмотра ---------- */

  function exitEdit(){
    const ed = LB && LB.edit;
    if (!ed) return;
    if (ed.wrap.parentNode) ed.wrap.parentNode.replaceChild(ed.pre, ed.wrap);
    LB.edit = null;
    LB.refs.edit.style.display = "";
    LB.refs.hint.textContent = LB.files.length > 1 ? "← → перелистывание · Esc закрыть" : "Esc закрыть";
  }

  function startEdit(it, d){
    const r = LB.refs;
    if (LB.edit) return;
    const pre = r.stage.querySelector(".lbpre");
    if (!pre) return;
    const wrap = el("div", "lbedit");
    const ta = el("textarea", "lbedit-ta");
    ta.value = d.text;
    ta.spellcheck = false;
    const bar = el("div", "lbedit-bar");
    const msg = el("span", "lbedit-msg",
                   d.encoding && d.encoding !== "utf-8" ? "кодировка файла: " + d.encoding : "");
    const ok = el("button", "lbbtn primary", "💾 Сохранить");
    ok.type = "button";
    const cancel = el("button", "lbbtn", "Отмена");
    cancel.type = "button";
    bar.appendChild(msg);
    bar.appendChild(ok);
    bar.appendChild(cancel);
    wrap.appendChild(ta);
    wrap.appendChild(bar);

    LB.edit = { it: it, i: LB.i, pre: pre, wrap: wrap, ta: ta, msg: msg, ok: ok,
                dirty: false, orig: d.text };
    pre.parentNode.replaceChild(wrap, pre);
    r.edit.style.display = "none";
    r.hint.textContent = "Ctrl+S сохранить · Esc отмена";
    ta.addEventListener("input", () => { LB.edit && (LB.edit.dirty = ta.value !== LB.edit.orig); });
    ta.addEventListener("keydown", e => {
      if ((e.ctrlKey || e.metaKey) && (e.key === "s" || e.key === "S")){ e.preventDefault(); saveEdit(); }
    });
    ok.onclick = saveEdit;
    cancel.onclick = cancelEdit;
    ta.focus();
  }

  function cancelEdit(){
    const ed = LB && LB.edit;
    if (!ed) return;
    if (ed.dirty && !window.confirm("Изменения не сохранены. Отменить правку?")) return;
    exitEdit();
  }

  function saveEdit(){
    const ed = LB && LB.edit;
    if (!ed || ed.ok.disabled) return;
    ed.ok.disabled = true;
    ed.msg.className = "lbedit-msg";
    ed.msg.textContent = "Сохраняю…";
    Promise.resolve(LB.opt.saveText(ed.it.rel, ed.ta.value)).then(res => {
      if (!LB || LB.edit !== ed) return;
      ed.ok.disabled = false;
      if (!res || !res.ok){
        ed.msg.className = "lbedit-msg err";
        ed.msg.textContent = (res && res.d && res.d.error) || "Не удалось сохранить";
        return;
      }
      const d = res.d || {};
      ed.orig = ed.ta.value;
      ed.dirty = false;
      ed.pre.textContent = ed.ta.value;         // предпросмотр под редактором — уже новый
      if (d.size != null) ed.it.size = d.size;
      if (d.mtime != null) ed.it.mtime = d.mtime;
      if (LB.textInfo) LB.textInfo.text = ed.ta.value;
      exitEdit();
      refreshMeta(ed.it);
      if (LB.opt.onSaved){ try { LB.opt.onSaved(ed.it); } catch (e) {} }
    }).catch(() => {
      if (!LB || LB.edit !== ed) return;
      ed.ok.disabled = false;
      ed.msg.className = "lbedit-msg err";
      ed.msg.textContent = "Не удалось сохранить";
    });
  }

  function show(i){
    if (!LB) return;
    const files = LB.files, opt = LB.opt, r = LB.refs;
    i = Math.max(0, Math.min(i, files.length - 1));
    LB.i = i;
    const it = files[i];

    if (LB.edit){                        // несохранённая правка в предыдущем файле
      if (LB.edit.dirty && !window.confirm("Изменения не сохранены. Перейти к другому файлу?")){
        LB.i = LB.edit.i;
        return;
      }
      exitEdit();
    }
    LB.textInfo = null;

    stopMedia(r.stage);
    r.frame = null;                      // старый iframe документа сейчас уберём
    for (const n of Array.prototype.slice.call(r.stage.children))
      if (n !== r.prev && n !== r.next) r.stage.removeChild(n);

    r.title.textContent = it.name;
    refreshMeta(it);
    r.edit.style.display = "none";
    r.up.href = opt.dlUrl(it.rel);
    r.up.setAttribute("download", it.name);
    r.tab.href = opt.fileUrl(it.rel);
    r.prev.disabled = i === 0;
    r.next.disabled = i === files.length - 1;
    r.hint.textContent = files.length > 1
      ? "← → перелистывание · Esc закрыть" + (kind(it.name) ? "" : " · предпросмотр недоступен, можно скачать")
      : "Esc закрыть";

    const k = kind(it.name);
    const fullUrl = opt.fileUrl(it.rel);

    if (k === "image"){
      const img = el("img", "lbimg");
      img.alt = it.name;
      const t = opt.thumbUrl ? opt.thumbUrl(it.rel) : null;
      img.src = t || fullUrl;
      if (t){
        img.classList.add("blur");
        const f = new Image();
        f.decoding = "async";
        f.onload = () => { if (LB && LB.i === i){ img.src = fullUrl; img.classList.remove("blur"); } };
        f.src = fullUrl;
      }
      r.stage.insertBefore(img, r.prev);
      preload(i + 1); preload(i - 1);

    } else if (k === "video"){
      const v = el("video", "lbvid");
      v.controls = true;
      v.playsInline = true;
      v.preload = "metadata";
      v.src = fullUrl;
      r.stage.insertBefore(v, r.prev);

    } else if (k === "audio"){
      const box = el("div", "lbaudio");
      box.appendChild(el("div", "gico2", "🎵"));
      box.appendChild(el("div", "lbl", it.name));
      const a = el("audio");
      a.controls = true;
      a.src = fullUrl;
      box.appendChild(a);
      r.stage.insertBefore(box, r.prev);

    } else if (k === "pdf"){
      const f = el("iframe", "lbpdf");
      f.src = fullUrl;                     // PDF встроенный просмотрщик браузера
      f.title = it.name;
      r.stage.insertBefore(f, r.prev);

    } else if ((k === "doc" || k === "sheet") && opt.docUrl){
      /* Word/Excel: сервер отдаёт готовый HTML, показываем в песочнице (без скриптов) */
      const box = el("div", "lbdocbox");
      box.appendChild(el("div", "lbdocmsg", "Загружаю…"));
      r.stage.insertBefore(box, r.prev);
      const mine = i;
      fetch(opt.docUrl(it.rel)).then(resp =>
        resp.json().then(d => ({ ok: resp.ok, d })).catch(() => ({ ok: false, d: null }))
      ).then(res => {
        if (!LB || LB.i !== mine) return;
        box.textContent = "";
        if (!res.ok || !res.d || !res.d.html){
          box.appendChild(noPreview(it, (res.d && res.d.error) || "Не удалось открыть документ", opt));
          return;
        }
        const f = el("iframe", "lbpdf lbdocframe");
        /* allow-scripts без allow-same-origin: документ в «песочнице» (у своего origin,
           без доступа к странице), скрипт внутри — только мостик клавиш (см. office._BRIDGE) */
        f.setAttribute("sandbox", "allow-scripts");
        f.title = it.name;
        f.srcdoc = res.d.html;
        r.frame = f;
        box.appendChild(f);
      }).catch(() => {
        if (!LB || LB.i !== mine) return;
        box.textContent = "";
        box.appendChild(noPreview(it, "Не удалось открыть документ", opt));
      });

    } else if (k === "text"){
      const pre = el("pre", "lbpre", "Загружаю…");
      r.stage.insertBefore(pre, r.prev);
      const mine = i;
      fetch(opt.textUrl(it.rel)).then(resp =>
        resp.json().then(d => ({ ok: resp.ok, d })).catch(() => ({ ok: false, d: null }))
      ).then(res => {
        if (!LB || LB.i !== mine) return;
        if (!res.ok){
          r.stage.removeChild(pre);
          r.stage.insertBefore(noPreview(it, res.d && res.d.error, opt), r.prev);
          return;
        }
        pre.textContent = res.d.text + (res.d.truncated ? "\n\n… показаны первые 2 МБ файла" : "");
        LB.textInfo = res.d;                 // для кнопки «✎ Изменить»
        if (opt.saveText && ext(it.name) === "txt" && !res.d.truncated)
          r.edit.style.display = "";
      }).catch(() => { if (LB && LB.i === mine) pre.textContent = "Не удалось прочитать файл"; });

    } else {
      r.stage.insertBefore(noPreview(it, null, opt), r.prev);
    }
  }

  function noPreview(it, msg, opt){
    const box = el("div", "lbno");
    box.appendChild(el("div", "big", opt.iconOf ? opt.iconOf(it.name, false) : "📄"));
    box.appendChild(el("div", "msg", msg || "Для этого типа файла предпросмотра нет"));
    const a = el("a", "lbbtn primary", "⬇ Скачать");
    a.href = opt.dlUrl(it.rel);
    a.setAttribute("download", it.name);
    box.appendChild(a);
    return box;
  }

  /* клавиши, пришедшие из iframe документа (postMessage из office._BRIDGE) */
  function hostKey(k){
    if (!LB) return;
    if (document.querySelector("dialog[open]")) return;
    if (k === "ArrowLeft"){ show(LB.i - 1); }
    else if (k === "ArrowRight"){ show(LB.i + 1); }
    else if (k === "Escape"){ close(); }
  }
  window.addEventListener("message", e => {
    const d = e.data;
    if (!LB || !d || !d.__cloudLb) return;
    const f = LB.refs.frame;
    if (f && f.contentWindow && e.source && e.source !== f.contentWindow) return;
    hostKey(d.__cloudLb);
  });

  function onKey(e){
    if (!LB) return;
    // открыт модальный диалог (напр. «Поделиться») — Esc и стрелки принадлежат ему
    if (document.querySelector("dialog[open]")) return;
    if (LB.edit){                      // в редакторе клавиши (стрелки, Home/End) — для текста
      if (e.key === "Escape"){ e.preventDefault(); e.stopPropagation(); cancelEdit(); }
      return;
    }
    if (e.key === "ArrowLeft"){ e.preventDefault(); e.stopPropagation(); show(LB.i - 1); }
    else if (e.key === "ArrowRight"){ e.preventDefault(); e.stopPropagation(); show(LB.i + 1); }
    else if (e.key === "Escape"){ e.preventDefault(); e.stopPropagation(); close(); }
  }

  return { grid: grid, open: open, close: close, kind: kind, ext: ext, isOpen: isOpen };
})();
