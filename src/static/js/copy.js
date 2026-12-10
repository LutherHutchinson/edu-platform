// кнопка появляется только там, где браузер даёт писать в буфер (https или localhost)
if (navigator.clipboard) {
  for (const block of document.querySelectorAll("[data-copy] pre")) {
    const button = document.createElement("button");
    button.type = "button";
    button.className = "copy";
    button.textContent = "Копировать";
    button.setAttribute("aria-live", "polite");
    button.addEventListener("click", async () => {
      await navigator.clipboard.writeText(block.textContent.trimEnd());
      button.textContent = "Скопировано";
      setTimeout(() => { button.textContent = "Копировать"; }, 2000);
    });
    // обёртка держит кнопку на месте, когда длинная строка прокручивается внутри pre
    const wrap = document.createElement("div");
    wrap.className = "snippet";
    block.replaceWith(wrap);
    wrap.append(block, button);
  }
}
