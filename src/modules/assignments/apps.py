from django.apps import AppConfig


class AssignmentsConfig(AppConfig):
    name = "modules.assignments"

    def ready(self):
        from modules.assignments.submitting import register_kinds

        register_kinds()
