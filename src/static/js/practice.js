// htmx не вставляет ответы 4xx и 5xx, без этого кнопка выглядела бы сломанной
const REFUSALS = {
  403: "Страница устарела. Обновите её или войдите заново.",
  404: "Задание больше недоступно. Обновите страницу.",
};

for (const name of ["htmx:responseError", "htmx:sendError"]) {
  document.addEventListener(name, (event) => {
    // опрос повторится сам, замена текста стёрла бы его вместе с триггером
    if (event.detail.elt.matches("[hx-trigger^=every]")) return;
    const box = document.getElementById("result");
    if (!box) return;
    const status = event.detail.xhr.status;
    box.textContent = status
      ? REFUSALS[status] || "Платформа ответила ошибкой. Попробуйте позже."
      : "Нет связи с платформой. Проверьте черновик и обновите страницу.";
  });
}
