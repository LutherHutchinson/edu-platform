from django.conf import settings

from modules.environments.contracts import CHECK, ENGINE_VERSIONS, POSTGRESQL, PRACTICE, PROJECT, SANDBOX, SQLITE


class EngineRefused(Exception):
    """Пара движок и версия не из таблицы или для этого вида среды ещё не поддержана."""


def resolve(kind, engine, version):
    """Адрес и ключ runner для пары; всё, чего нет в таблице, отклоняется."""
    # type-проверка строк: ключи словаря сравниваются по значению, а не по типу
    if not (isinstance(engine, str) and isinstance(version, str)) or ENGINE_VERSIONS.get(engine) != version:
        raise EngineRefused("engine is not allowed")
    if engine == POSTGRESQL and kind == CHECK:
        return settings.CHECK_RUNNER_URL, settings.CHECK_RUNNER_CAPABILITY_KEY
    if engine == POSTGRESQL and kind in (PRACTICE, SANDBOX, PROJECT):
        return settings.RUNNER_URL, settings.RUNNER_CAPABILITY_KEY
    # у SQLite проверочная копия это такой же файл на том же runner, отдельного кластера нет
    if engine == SQLITE and kind in (PRACTICE, SANDBOX, CHECK):
        return settings.SQLITE_RUNNER_URL, settings.SQLITE_RUNNER_CAPABILITY_KEY
    raise EngineRefused("engine is not allowed for this environment")
