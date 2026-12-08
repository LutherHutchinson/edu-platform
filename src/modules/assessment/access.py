from modules.assessment.exceptions import Forbidden

SERVICE = "service"


def require_content(actor):
    if not (actor.mfa_passed and actor.has_role("content")):
        raise Forbidden("content role with MFA is required")


def is_service(actor):
    return actor.user_uuid is None and actor.has_role(SERVICE)


def require_service(actor):
    if not is_service(actor):
        raise Forbidden("the command is for the service role")
