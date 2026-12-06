from dataclasses import dataclass

from edu_runner.cluster import Cluster, Control


@dataclass(frozen=True)
class Config:
    host: str
    port: int
    capability_key: bytes
    registry_path: str
    cluster: Cluster
    max_running: int
    max_sessions: int
    session_ttl: float
    ceilings: dict
    max_wait_ms: int


def load(env):
    """Секреты только из окружения; нет ключа или адреса кластера, значит не стартуем."""
    host, port = env["LEARNING_DB_HOST"], int(env.get("LEARNING_DB_PORT", 5432))
    control = Control(host, port, "runner_control", env["LEARNING_RUNNER_PASSWORD"])
    cluster = Cluster(host, port, env["LEARNING_ROLE_KEY"].encode(), control)
    return Config(
        host=env.get("RUNNER_HOST", "127.0.0.1"),
        port=int(env.get("RUNNER_PORT", 8080)),
        capability_key=env["RUNNER_CAPABILITY_KEY"].encode(),
        registry_path=env.get("RUNNER_REGISTRY_PATH", "registry.sqlite"),
        cluster=cluster,
        max_running=int(env.get("RUNNER_MAX_RUNNING", 8)),
        max_sessions=int(env.get("RUNNER_MAX_SESSIONS", 32)),
        session_ttl=float(env.get("RUNNER_SESSION_TTL", 50)),
        ceilings={
            "timeout_ms": int(env.get("RUNNER_MAX_TIMEOUT_MS", 30_000)),
            "max_rows": int(env.get("RUNNER_MAX_ROWS", 10_000)),
            "max_bytes": int(env.get("RUNNER_MAX_BYTES", 5_000_000)),
        },
        max_wait_ms=int(env.get("RUNNER_MAX_WAIT_MS", 30_000)),
    )
