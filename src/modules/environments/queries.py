from modules.environments.access import owned


def get(actor, environment):
    return owned(actor, environment).to_ref()
