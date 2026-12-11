// textarea цвет не умеет: под прозрачным текстом лежит раскрашенная копия
(() => {
  const area = document.getElementById("sql");
  if (!area) return;

  // на больших текстах перерисовка на каждый символ тормозит набор
  const LIMIT = 20000;
  const KEYWORDS = new Set(
    `add all alter analyze and any array as asc begin between bigint bigserial boolean by bytea cascade case cast char
     check coalesce collate column commit conflict constraint create cross current current_date current_timestamp
     database date decimal declare default delete desc distinct do double drop each else end except exists explain
     false fetch filter first float following for foreign from full function grant group having if ilike in index
     inner insert instead int integer intersect interval into is join json jsonb key language last lateral left like
     limit materialized natural no not nothing null nulls numeric of offset on only or order outer over partition
     precision preceding primary procedure range real recursive references rename replace restrict returning returns
     revoke right rollback row rows savepoint schema select sequence serial set show smallint table temp temporary
     text then time timestamp timestamptz to transaction trigger true truncate unbounded union unique update using
     uuid vacuum values varchar view when where window with`.split(/\s+/),
  );
  const FUNCTIONS = `abs array_agg avg coalesce concat count date_trunc dense_rank extract greatest json_agg lag lead
    least length lower max min now nullif rank round row_number string_agg substring sum trim upper`.split(/\s+/);
  // после этих слов имя со скобкой это таблица, а не функция
  const TABLE_AFTER = new Set(["into", "table", "references", "exists"]);
  // комментарий, строка, имя в кавычках, число, слово
  const TOKEN =
    /(--[^\n]*|\/\*[\s\S]*?(?:\*\/|$))|('(?:[^']|'')*'?|\$([A-Za-z_]\w*)?\$[\s\S]*?(?:\$\3\$|$))|("(?:[^"]|"")*"?)|(\b\d+(?:\.\d+)?\b)|([\p{L}_][\p{L}\p{N}_$]*)/gu;

  function kind(match, previous) {
    const [, comment, string, , , number, word] = match;
    if (comment) return "c";
    if (string) return "s";
    if (number) return "m";
    if (!word) return "";
    if (KEYWORDS.has(word.toLowerCase())) return "k";
    const called = /^\s*\(/.test(match.input.slice(match.index + word.length));
    return called && !TABLE_AFTER.has(previous) ? "nf" : "";
  }

  function mark(sql) {
    const parts = [];
    let done = 0;
    let previous = "";
    for (const match of sql.matchAll(TOKEN)) {
      const css = kind(match, previous);
      previous = match[0].toLowerCase();
      if (!css) continue;
      const span = document.createElement("span");
      span.className = css;
      span.textContent = match[0];
      parts.push(sql.slice(done, match.index), span);
      done = match.index + match[0].length;
    }
    parts.push(sql.slice(done));
    return parts;
  }

  const box = document.createElement("div");
  const view = document.createElement("pre");
  box.className = "code-input";
  view.setAttribute("aria-hidden", "true");
  area.before(box);
  box.append(view, area);

  function scroll() {
    view.scrollTop = area.scrollTop;
  }

  function paint() {
    const small = area.value.length <= LIMIT;
    box.classList.toggle("painted", small);
    // без хвостового перевода строки pre теряет последнюю пустую строку
    view.replaceChildren(...(small ? [...mark(area.value), "\n"] : []));
    scroll();
  }

  const list = document.createElement("ul");
  list.id = "sql-hints";
  list.className = "code-hints";
  list.setAttribute("role", "listbox");
  list.hidden = true;
  box.append(list);
  area.setAttribute("aria-controls", list.id);
  let active = 0;
  // Enter принимает подсказку, только если её выбрали стрелками, иначе он переносит строку
  let chosen = false;
  let typing = false;

  // имена из базы задания; вне схемы public имя приходит со схемой: shop.Items
  const tables = Object.entries(JSON.parse(document.getElementById("sql-tables")?.textContent || "{}"));
  const columnsOf = new Map();
  const schemaTables = new Map();
  const dbNames = [];

  // имя с заглавными или пробелом PostgreSQL найдёт только в кавычках
  function quoted(name) {
    return /^[\p{Ll}_][\p{Ll}\p{N}_$]*$/u.test(name) ? name : `"${name.replaceAll('"', '""')}"`;
  }

  for (const [full, columns] of tables) {
    const [schema, table] = full.includes(".") ? full.split(/\.(.*)/s) : [null, full];
    const shown = (schema ? `${quoted(schema)}.` : "") + quoted(table);
    // ключ без кавычек и в нижнем регистре: так имя совпадёт с тем, что напишет студент
    columnsOf.set(full.toLowerCase(), columns.map(quoted));
    dbNames.push(shown, ...columns.map(quoted));
    if (schema) schemaTables.set(schema.toLowerCase(), [...(schemaTables.get(schema.toLowerCase()) ?? []), quoted(table)]);
  }

  const NAME = `(?:"(?:[^"]|"")+"|[\\p{L}\\p{N}_$]+)`;
  const QUALIFIER = /([\p{L}_][\p{L}\p{N}_$]*)\.$/u;

  // столбцы таблицы с таким именем или псевдонимом из FROM и JOIN
  function columnsFor(name) {
    const direct = columnsOf.get(name.toLowerCase());
    if (direct) return direct;
    const alias = new RegExp(
      `\\b(?:from|join)\\s+(${NAME}(?:\\.${NAME})?)\\s+(?:as\\s+)?${name.replaceAll("$", "\\$")}(?![\\p{L}\\p{N}_$])`,
      "iu",
    );
    const table = area.value.match(alias)?.[1].replace(/"((?:[^"]|"")+)"/g, (_, inner) => inner.replaceAll('""', '"'));
    return table && columnsOf.get(table.toLowerCase());
  }

  // null внутри комментария и строки: там подсказки только мешают
  function prefix() {
    const head = area.value.slice(0, area.selectionStart);
    const last = [...head.matchAll(TOKEN)].pop();
    if (last && last.index + last[0].length === head.length && (last[1] || last[2] || last[4])) return null;
    return head.match(/[\p{L}_][\p{L}\p{N}_$]*$/u)?.[0] ?? "";
  }

  function candidates(word) {
    const low = word.toLowerCase();
    const qualifier = area.value.slice(0, area.selectionStart - word.length).match(QUALIFIER)?.[1];
    const scoped = qualifier && (columnsFor(qualifier) || schemaTables.get(qualifier.toLowerCase()));
    if (!scoped && !word) return [];
    const found = new Map();
    for (const item of scoped || [...dbNames, ...otherNames(word)]) {
      const key = item.replaceAll('"', "").toLowerCase();
      if (key.startsWith(low) && !found.has(key)) found.set(key, item);
    }
    // слово уже набрано целиком: Enter должен переносить строку
    return found.has(low) ? [] : [...found.values()].slice(0, 8);
  }

  // слова из самого запроса, затем язык
  function otherNames(word) {
    const upper = word === word.toUpperCase();
    const rest = area.value.slice(0, area.selectionStart - word.length) + " " + area.value.slice(area.selectionStart);
    const own = [...rest.matchAll(TOKEN)].map((match) => match[6]).filter(Boolean);
    const common = [...KEYWORDS, ...FUNCTIONS].map((item) => (upper ? item.toUpperCase() : item));
    return [...own, ...common];
  }

  function close() {
    list.hidden = true;
    area.removeAttribute("aria-activedescendant");
  }

  function select(index) {
    const items = [...list.children];
    active = (index + items.length) % items.length;
    items.forEach((item, i) => item.setAttribute("aria-selected", i === active));
    area.setAttribute("aria-activedescendant", items[active].id);
  }

  // координаты курсора берём из слоя подсветки: там тот же текст с теми же переносами
  function caret() {
    const walker = document.createTreeWalker(view, NodeFilter.SHOW_TEXT);
    let left = area.selectionStart;
    let node = walker.nextNode();
    while (node && left > node.length) {
      left -= node.length;
      node = walker.nextNode();
    }
    const range = document.createRange();
    range.setStart(node, left);
    return range.getBoundingClientRect();
  }

  function place() {
    const at = caret();
    const outer = box.getBoundingClientRect();
    list.style.top = `${at.bottom - outer.top + 2}px`;
    list.style.left = `${Math.max(0, Math.min(at.left - outer.left, outer.width - list.offsetWidth))}px`;
  }

  function suggest() {
    const word = prefix();
    const words = word !== null && box.classList.contains("painted") && !area.readOnly ? candidates(word) : [];
    if (!words.length) return close();
    list.replaceChildren(
      ...words.map((text, i) => {
        const item = document.createElement("li");
        item.id = `sql-hint-${i}`;
        item.setAttribute("role", "option");
        item.textContent = text;
        return item;
      }),
    );
    list.hidden = false;
    chosen = false;
    select(0);
    place();
  }

  function accept(text) {
    const end = area.selectionStart;
    area.setSelectionRange(end - (prefix()?.length ?? 0), end);
    // execCommand устарел, но только он сохраняет отмену через Ctrl+Z
    if (!document.execCommand("insertText", false, text)) {
      area.setRangeText(text, area.selectionStart, area.selectionEnd, "end");
      paint();
    }
    close();
  }

  area.addEventListener("input", (event) => {
    // автопрокрутка от ввода шлёт scroll сразу после input и не должна закрывать список
    typing = true;
    requestAnimationFrame(() => (typing = false));
    paint();
    if (event.inputType === "insertText" || event.inputType === "deleteContentBackward") suggest();
    else close();
  });
  area.addEventListener("keydown", (event) => {
    if (event.isComposing) return;
    if (event.ctrlKey && event.code === "Space") {
      event.preventDefault();
      return suggest();
    }
    if (list.hidden || event.ctrlKey || event.metaKey || event.altKey || event.shiftKey) return;
    if (event.key === "ArrowDown" || event.key === "ArrowUp") {
      chosen = true;
      select(active + (event.key === "ArrowDown" ? 1 : -1));
    } else if (event.key === "Tab" || (event.key === "Enter" && chosen)) accept(list.children[active].textContent);
    else if (event.key === "Escape") close();
    else {
      if (["ArrowLeft", "ArrowRight", "Home", "End"].includes(event.key)) close();
      return;
    }
    event.preventDefault();
  });
  // mousedown, чтобы поле не успело потерять фокус
  list.addEventListener("mousedown", (event) => {
    event.preventDefault();
    if (event.target.matches("li")) accept(event.target.textContent);
  });
  area.addEventListener("blur", close);
  area.addEventListener("click", close);
  area.addEventListener("scroll", () => typing || close());
  // сброс формы меняет текст без события input
  area.form?.addEventListener("reset", () => setTimeout(paint));
  area.addEventListener("scroll", scroll);
  // браузер может восстановить текст формы уже после загрузки скрипта
  window.addEventListener("pageshow", paint);
  paint();
})();
