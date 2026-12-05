def register(actor, email, password, full_name):
    raise NotImplementedError


def authenticate(actor, email, password, totp):
    raise NotImplementedError


def assign_role(actor, user, role, scope):
    raise NotImplementedError


def revoke_role(actor, user, role, scope):
    raise NotImplementedError


def bootstrap_admin(actor, email):
    raise NotImplementedError


def enroll_totp(actor, email, password):
    raise NotImplementedError


def confirm_totp(actor, email, password, totp):
    raise NotImplementedError
