import pytest
from storage_support import files_setting


@pytest.fixture(autouse=True)
def root(settings, tmp_path):
    """Каталог файлов storage во временной папке теста."""
    files_setting(settings, tmp_path / "files")
    return tmp_path
