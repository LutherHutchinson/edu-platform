from django.apps import AppConfig


class EnvironmentsConfig(AppConfig):
    name = "modules.environments"

    def ready(self):
        from modules.environments.provisioning import register_kinds

        register_kinds()
