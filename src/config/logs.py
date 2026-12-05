import logging
import traceback


class SafeFormatter(logging.Formatter):
    def formatException(self, exc_info):
        # в тексте исключения БД цитирует значения строк, поэтому только стек и класс
        kind, _, tb = exc_info
        return "".join(traceback.format_tb(tb)) + kind.__name__
