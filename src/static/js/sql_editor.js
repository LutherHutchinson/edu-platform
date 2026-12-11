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

  area.addEventListener("input", paint);
  area.addEventListener("scroll", scroll);
  // браузер может восстановить текст формы уже после загрузки скрипта
  window.addEventListener("pageshow", paint);
  paint();
})();
