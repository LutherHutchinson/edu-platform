import contextlib
import socket
import threading

import cluster


class CutProxy:
    """TCP-прокси: передаёт запрос с меткой серверу и рвёт связь вместо ответа."""

    def __init__(self, marker, on_request=False):
        self.marker = marker.encode()
        self.on_request = on_request
        self.seen = 0
        self._open = []
        self._srv = socket.create_server((cluster.HOST, 0))
        self.port = self._srv.getsockname()[1]
        threading.Thread(target=self._accept, daemon=True).start()

    def close(self):
        self._srv.close()
        for sock in self._open:
            _drop(sock)

    def _accept(self):
        while True:
            try:
                client, _ = self._srv.accept()
            except OSError:
                return
            server = socket.create_connection((cluster.HOST, cluster.PORT))
            self._open += [client, server]
            cut = threading.Event()
            threading.Thread(target=self._upstream, args=(client, server, cut), daemon=True).start()
            threading.Thread(target=self._downstream, args=(client, server, cut), daemon=True).start()

    def _upstream(self, client, server, cut):
        try:
            while data := client.recv(65536):
                if self.marker in data:
                    self.seen += 1
                    cut.set()
                server.sendall(data)
                if cut.is_set() and self.on_request:
                    # клиент теряет связь сразу, сервер об этом не знает и продолжает запрос
                    client.shutdown(socket.SHUT_RDWR)
                    return
        except OSError:
            pass

    def _downstream(self, client, server, cut):
        try:
            while data := server.recv(65536):
                # ответ пришёл, значит сервер запрос выполнил, но клиент об этом не узнает
                if cut.is_set():
                    break
                client.sendall(data)
        except OSError:
            pass
        _drop(client)
        _drop(server)


class BlackholeProxy(CutProxy):
    """Первые times запросов с меткой не доходят до сервера, соединение остаётся открытым."""

    def __init__(self, marker, times):
        self.times = times
        super().__init__(marker)

    def _upstream(self, client, server, cut):
        with contextlib.suppress(OSError):
            while data := client.recv(65536):
                if self.marker in data and self.seen < self.times:
                    self.seen += 1
                    cut.set()
                if not cut.is_set():
                    server.sendall(data)


class MuteProxy(CutProxy):
    """Запрос с меткой доходит, но ни ответ, ни разрыв связи до клиента не доходят."""

    def _downstream(self, client, server, cut):
        with contextlib.suppress(OSError):
            while data := server.recv(65536):
                if not cut.is_set():
                    client.sendall(data)
        if not cut.is_set():
            _drop(client)
        _drop(server)


def _drop(sock):
    with contextlib.suppress(OSError):
        sock.shutdown(socket.SHUT_RDWR)
    sock.close()
