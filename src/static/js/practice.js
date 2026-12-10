// htmx не вставляет ответы 4xx и 5xx, без этого кнопка выглядела бы сломанной
for (const name of ["htmx:responseError", "htmx:sendError"]) {
  document.addEventListener(name, () => {
    const box = document.getElementById("result");
    if (box) box.textContent = "Нет связи с платформой. Проверьте черновик и обновите страницу.";
  });
}
