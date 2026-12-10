import socket
import threading

from runner_support import KEY

from edu_runner.registry import Registry
from edu_runner.server import make_server

# профиль WORK-CR-005
CLIENTS = 120
REQUEST = b"GET /unknown HTTP/1.1\r\nHost: runner\r\nConnection: close\r\n\r\n"


def answered(conn):
    try:
        conn.sendall(REQUEST)
        return conn.recv(12).startswith(b"HTTP/1.")
    except OSError:
        return False


def test_connections_made_while_the_server_is_busy_are_all_answered(tmp_path):
    server = make_server(("127.0.0.1", 0), KEY, Registry(tmp_path / "registry.sqlite"), executor=None)
    opened = []
    thread = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.02}, daemon=True)
    try:
        # accept ещё не вызывается: подключения ждут в очереди ядра, как при занятом сервере
        for _ in range(CLIENTS):
            try:
                opened.append(socket.create_connection(server.server_address, timeout=1))
            except OSError:
                break
        thread.start()
        got = sum(answered(conn) for conn in opened)
    finally:
        for conn in opened:
            conn.close()
        if thread.is_alive():
            server.shutdown()
        server.server_close()

    assert got == CLIENTS
