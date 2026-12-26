from select import select
import socket
from socketserver import BaseRequestHandler, ThreadingTCPServer
from threading import Event, Thread
from time import monotonic, sleep

import psutil


class QdrantRelay(ThreadingTCPServer):
    def __init__(self, upstream, qdrant):
        self.upstream = upstream
        self.qdrant = qdrant
        self.root_pid = qdrant.root_pid
        self.stopping = Event()
        super().__init__(("127.0.0.1", 0), RelayConnection)
        try:
            Thread(target=self.serve_forever, kwargs={"poll_interval": 0.1}, daemon=True).start()
        except BaseException:
            self.server_close()
            raise

    def server_bind(self):
        self.socket.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        super().server_bind()

    @property
    def url(self):
        host, port = self.server_address
        return f"http://{host}:{port}"

    def owns_peer(self, upstream):
        remote, local = upstream.getpeername(), upstream.getsockname()
        deadline = monotonic() + 0.25
        while not self.stopping.is_set():
            peers = [conn for conn in psutil.net_connections(kind="tcp4")
                     if conn.status == psutil.CONN_ESTABLISHED and conn.laddr == remote and conn.raddr == local]
            if peers:
                return (len(peers) == 1 and peers[0].pid == self.root_pid
                        and self.qdrant.owns(self.root_pid))
            if monotonic() >= deadline:
                break
            sleep(0.01)
        return False

    def stop(self):
        self.stopping.set()
        self.shutdown()

    def handle_error(self, request, client_address):
        print("Qdrant relay closed a connection after an internal error (raw diagnostic suppressed)")


class RelayConnection(BaseRequestHandler):
    def handle(self):
        relay = self.server
        try:
            with socket.create_connection(relay.upstream, timeout=1) as upstream:
                if not relay.owns_peer(upstream):
                    return
                self.request.settimeout(1)
                peers = {self.request: upstream, upstream: self.request}
                while peers and not relay.stopping.is_set():
                    readable, _, _ = select(list(peers), [], [], 0.1)
                    for source in readable:
                        data = source.recv(65536)
                        if data:
                            peers[source].sendall(data)
                        else:
                            peers.pop(source).shutdown(socket.SHUT_WR)
        except (OSError, psutil.Error):
            pass
