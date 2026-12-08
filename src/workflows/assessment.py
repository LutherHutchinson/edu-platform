KIND = "assessment.check"
ATTEMPTS = 3
READY_WAIT = 120
_registered = False


class NotReady(Exception):
    pass


def pause(seconds):
    raise NotImplementedError


def register():
    raise NotImplementedError


def on_accepted(event_id, payload):
    raise NotImplementedError


def run(ref, attempt=1, beat=None):
    raise NotImplementedError


def reconcile(ref):
    raise NotImplementedError
