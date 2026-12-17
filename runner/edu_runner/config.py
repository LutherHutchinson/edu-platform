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
    engine: str = "postgresql"
    sqlite_root: str | None = None


def load(env):
    """Секреты только из окружения; нет ключа или адреса кластера, значит не стартуем."""
    engine = env.get("RUNNER_ENGINE", "postgresql")
    if engine not in ("postgresql", "sqlite"):
        raise ValueError(f"unsupported engine {engine}")
    root = env["RUNNER_SQLITE_ROOT"] if engine == "sqlite" else None
    cluster = None if engine == "sqlite" else _cluster(env)
    ceilings = {
        "timeout_ms": int(env.get("RUNNER_MAX_TIMEOUT_MS", 30_000)),
        "max_rows": int(env.get("RUNNER_MAX_ROWS", 10_000)),
        "max_bytes": int(env.get("RUNNER_MAX_BYTES", 5_000_000)),
    }
    if engine == "sqlite":
        # квота файла приходит из запроса, но не больше потолка экземпляра
        ceilings["max_db_bytes"] = int(env.get("RUNNER_MAX_DB_BYTES", 100 * 1024 * 1024))
    return Config(
        host=env.get("RUNNER_HOST", "127.0.0.1"),
        port=int(env.get("RUNNER_PORT", 8080)),
        capability_key=env["RUNNER_CAPABILITY_KEY"].encode(),
        registry_path=env.get("RUNNER_REGISTRY_PATH", "registry.sqlite"),
        cluster=cluster,
        max_running=int(env.get("RUNNER_MAX_RUNNING", 8)),
        max_sessions=int(env.get("RUNNER_MAX_SESSIONS", 32)),
        session_ttl=float(env.get("RUNNER_SESSION_TTL", 50)),
        ceilings=ceilings,
        max_wait_ms=int(env.get("RUNNER_MAX_WAIT_MS", 30_000)),
        engine=engine,
        sqlite_root=root,
    )


def _cluster(env):
    host, port = env["LEARNING_DB_HOST"], int(env.get("LEARNING_DB_PORT", 5432))
    control = Control(host, port, "runner_control", env["LEARNING_RUNNER_PASSWORD"])
    return Cluster(host, port, env["LEARNING_ROLE_KEY"].encode(), control)
