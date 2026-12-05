from django.conf import settings


def staff_idle_timeout(get_response):
    """Сессия сотрудника живёт ограниченное время после последнего запроса."""

    def middleware(request):
        response = get_response(request)
        # срок задаётся на каждый ответ, иначе отсчёт шёл бы от входа, а не от последнего запроса
        if request.session.get("mfa_passed"):
            request.session.set_expiry(settings.STAFF_IDLE_TIMEOUT)
        return response

    return middleware
