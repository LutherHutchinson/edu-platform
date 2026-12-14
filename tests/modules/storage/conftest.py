import pytest


@pytest.fixture(autouse=True)
def root(settings, tmp_path):
    """Каталог файлов storage во временной папке теста."""
    files = {"BACKEND": "django.core.files.storage.FileSystemStorage", "OPTIONS": {"location": str(tmp_path / "files")}}
    settings.STORAGES = {**settings.STORAGES, "files": files}
    return tmp_path
