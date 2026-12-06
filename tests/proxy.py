import contextlib
import socket
import threading
import time


class Proxy:
    """TCP-прокси к кластеру: можно рвать соединения и глушить трафик, не трогая сервер."""

    def __init__(self, port, host="127.0.0.1", delay=0.0):
        self._target = (host, port)
        self.delay = delay
        self.accepted = 0
        self.blackhole = False
        self._open = []
        self._srv = socket.create_server((host, 0))
        self.port = self._srv.getsockname()[1]
        threading.Thread(target=self._accept, daemon=True).start()

    def cut(self):
        for sock in self._open:
            _drop(sock)
        self._open = []

    def close(self):
        self._srv.close()
        self.cut()

    def _accept(self):
        while True:
            try:
                client, _ = self._srv.accept()
            except OSError:
                return
            self.accepted += 1
            self._open.append(client)
            if self.blackhole:
                continue
            time.sleep(self.delay)
            server = socket.create_connection(self._target)
            self._open.append(server)
            threading.Thread(target=_pump, args=(client, server), daemon=True).start()
            threading.Thread(target=_pump, args=(server, client), daemon=True).start()


def _pump(src, dst):
    with contextlib.suppress(OSError):
        while data := src.recv(65536):
            dst.sendall(data)
    _drop(src)
    _drop(dst)


def _drop(sock):
    with contextlib.suppress(OSError):
        sock.shutdown(socket.SHUT_RDWR)
    sock.close()
