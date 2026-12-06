import pytest

from edu_runner.config import load

ENV = {
    "RUNNER_CAPABILITY_KEY": "cap-key",
    "LEARNING_ROLE_KEY": "role-key",
    "LEARNING_DB_HOST": "learning-db",
    "LEARNING_RUNNER_PASSWORD": "runner-pw",
}


def test_defaults_and_keys_as_bytes():
    cfg = load(ENV)

    assert cfg.capability_key == b"cap-key"
    assert cfg.cluster.role_key == b"role-key"
    assert (cfg.cluster.host, cfg.cluster.port) == ("learning-db", 5432)
    assert (cfg.host, cfg.port) == ("127.0.0.1", 8080)


@pytest.mark.parametrize(
    "name", ["RUNNER_CAPABILITY_KEY", "LEARNING_ROLE_KEY", "LEARNING_DB_HOST", "LEARNING_RUNNER_PASSWORD"]
)
def test_missing_required_value_stops_the_start(name):
    env = {k: v for k, v in ENV.items() if k != name}

    with pytest.raises(KeyError, match=name):
        load(env)


def test_values_come_from_the_environment():
    cfg = load({**ENV, "RUNNER_HOST": "0.0.0.0", "RUNNER_PORT": "9000", "LEARNING_DB_PORT": "55420"})

    assert (cfg.host, cfg.port, cfg.cluster.port) == ("0.0.0.0", 9000, 55420)
