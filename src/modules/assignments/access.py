from modules.assignments.exceptions import Forbidden


def require_content(actor):
    if not (actor.mfa_passed and actor.has_role("content")):
        raise Forbidden("content role with MFA is required")
