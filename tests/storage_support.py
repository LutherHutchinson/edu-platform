from modules.storage import commands


def files_setting(settings, root):
    files = {"BACKEND": "django.core.files.storage.FileSystemStorage", "OPTIONS": {"location": str(root)}}
    settings.STORAGES = {**settings.STORAGES, "files": files}


def new_file(who, name="slides.pdf", content=b"%PDF-1.7 lecture"):
    session = commands.start_upload(who, name, len(content))
    return commands.complete_upload(who, session.uuid, content)
