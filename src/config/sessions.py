import time

from django.conf import settings


def staff_session_limits(get_response):
    """Сессия сотрудника ограничена временем бездействия и общим сроком от входа."""

    def middleware(request):
        response = get_response(request)
        session = request.session
        # непрочитанную сессию не загружаем: health не должен зависеть от БД и продлевать вход
        if session.accessed and session.get("mfa_passed"):
            _limit(session)
        return response

    return middleware


def _limit(session):
    left = session.get("authenticated_at", 0) + settings.STAFF_SESSION_LIMIT - time.time()
    # ноль в set_expiry означает cookie до закрытия браузера, поэтому меньше секунды уже конец
    if left < 1:
        session.flush()
    else:
        # срок задаётся на каждый ответ, иначе отсчёт бездействия шёл бы от входа
        session.set_expiry(min(settings.STAFF_IDLE_TIMEOUT, int(left)))
