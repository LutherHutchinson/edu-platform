from dataclasses import dataclass

from edu_runner.cluster import Cluster, Control


@dataclass(frozen=True)
class Config:
    host: str
    port: int
    capability_key: bytes
    registry_path: str
    cluster: Cluster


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
    )
