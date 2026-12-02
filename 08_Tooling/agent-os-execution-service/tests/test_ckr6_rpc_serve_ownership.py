"""``GatewayRpcServer.serve`` owns the connection socket: it closes it on every exit path, and only after the
sessions that connection opened have been released (a failing close must never strand a session)."""
import errno
import socket
import types

from agent_os_execution_service.ckr6_model_gateway.rpc import GatewayRpcServer

from test_ckr6_model_gateway import build, request


class NoMakefile(socket.socket):
    def makefile(self, *_args, **_kw):
        raise OSError("simulated setup failure")


def test_rpc_serve_closes_the_socket_it_owns_on_every_exit_path():
    gateway, *_ = build()
    server = GatewayRpcServer(gateway, request(prompt=""))
    for sock_type in (socket.socket, NoMakefile):  # peer hang-up, then a failure before any frame is read
        a, b = socket.socketpair()
        sock = sock_type(fileno=a.detach())
        b.close()
        try:
            server.serve(sock)
        except OSError:
            pass
        assert sock.fileno() == -1, sock_type


class ClosingFails(socket.socket):
    def close(self):
        super().close()
        raise OSError(errno.EIO, "simulated close(2) failure")


class OpenOnlyGateway:
    """Just enough gateway for one ``open`` frame: it hands out a session and records every release."""

    def __init__(self):
        self.released = []

    def open_session(self, request, cancel=None):
        return types.SimpleNamespace(admitted=True, reason="admitted", session="session-1")

    def session_close(self, token):
        self.released.append(token)


def _serve_one_open_frame(sock_type):
    gateway = OpenOnlyGateway()
    server = GatewayRpcServer(gateway, request(prompt=""), max_opens=1)
    a, b = socket.socketpair()
    sock = sock_type(fileno=a.detach())
    b.sendall(b'{"method": "open"}\n')
    b.shutdown(socket.SHUT_WR)  # the worker hangs up after its frame
    try:
        server.serve(sock)
        error = None
    except OSError as exc:
        error = exc
    b.close()
    return gateway, sock, error


def test_every_session_a_connection_opened_is_released_and_its_socket_closed_when_it_ends():  # positive control
    gateway, sock, error = _serve_one_open_frame(socket.socket)
    assert error is None and gateway.released == ["session-1"] and sock.fileno() == -1


def test_sessions_are_released_even_when_closing_the_socket_fails():
    gateway, _sock, error = _serve_one_open_frame(ClosingFails)
    assert isinstance(error, OSError) and error.errno == errno.EIO  # the close failure is not swallowed...
    assert gateway.released == ["session-1"]  # ...but it must never strand the sessions this connection opened
