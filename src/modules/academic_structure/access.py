from modules.academic_structure.exceptions import Forbidden


def require_staff(actor):
    if not (actor.mfa_passed and (actor.is_admin or actor.has_role("teacher"))):
        raise Forbidden("teacher or admin with MFA is required")


def require_transfer(actor):
    if not (actor.mfa_passed and (actor.is_admin or actor.has_role("transfer_officer"))):
        raise Forbidden("transfer officer or admin with MFA is required")


def require_registrar(actor):
    if not (actor.mfa_passed and (actor.is_admin or actor.has_role("teacher") or actor.has_role("transfer_officer"))):
        raise Forbidden("teacher, transfer officer or admin with MFA is required")
