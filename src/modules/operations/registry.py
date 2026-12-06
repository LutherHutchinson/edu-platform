from collections.abc import Callable
from dataclasses import dataclass

from modules.operations.exceptions import Conflict


@dataclass(frozen=True)
class Kind:
    handler: Callable
    reconcile: Callable
    retry_safe: bool


# реестры живут в памяти процесса и заполняются модулями при старте
_kinds = {}
_subscribers = {}


def register(kind, handler, reconcile, retry_safe=False):
    if kind in _kinds:
        raise Conflict(f"operation kind {kind} is already registered")
    _kinds[kind] = Kind(handler, reconcile, retry_safe)


def get(kind):
    return _kinds.get(kind)


def subscribe(event_type, consumer, handler):
    _subscribers.setdefault(event_type, []).append((consumer, handler))


def subscribers(event_type):
    return list(_subscribers.get(event_type, []))
