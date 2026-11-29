"""TCP/TLS Initiator and Acceptor transports wired to FixSessionEngine."""

from __future__ import annotations

import socket
import ssl
import threading
import time
from typing import Optional

from fix_gateway.session.engine import FixSessionEngine
from fix_gateway.transport.framing import FixStreamFramer
from fix_gateway.transport.tls import (
    TlsConfig,
    build_client_ssl_context,
    build_server_ssl_context,
)


class FixTcpAcceptor:
    """Single-session local TCP/TLS FIX acceptor supporting clean reconnects and restart recovery."""

    def __init__(
        self,
        host: str,
        port: int,
        session: FixSessionEngine,
        tls_config: Optional[TlsConfig] = None,
        socket_timeout_sec: float = 0.25,
    ) -> None:
        self._host = host
        self._port = port
        self._session = session
        self._tls_config = tls_config or TlsConfig(enabled=False)
        self._socket_timeout = socket_timeout_sec
        self._server_sock: Optional[socket.socket] = None
        self._client_sock: Optional[socket.socket] = None
        self._client_lock = threading.Lock()
        self._stop_event = threading.Event()
        self._accept_thread: Optional[threading.Thread] = None
        self._heartbeat_thread: Optional[threading.Thread] = None
        self._ssl_ctx: Optional[ssl.SSLContext] = None
        self._bound_port: int = port

        self._session.set_send_handler(self._send_bytes)
        self._session.set_disconnect_handler(self._handle_session_disconnect)

    @property
    def port(self) -> int:
        return self._bound_port

    def start(self) -> None:
        if self._tls_config.enabled:
            self._ssl_ctx = build_server_ssl_context(self._tls_config)
        srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        srv.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        srv.bind((self._host, self._port))
        srv.listen(5)
        srv.settimeout(self._socket_timeout)
        self._bound_port = srv.getsockname()[1]
        self._server_sock = srv
        self._stop_event.clear()

        self._accept_thread = threading.Thread(
            target=self._accept_loop, name=f"fix-acceptor-{self._bound_port}", daemon=True
        )
        self._accept_thread.start()

        self._heartbeat_thread = threading.Thread(
            target=self._heartbeat_loop, name=f"fix-acceptor-hb-{self._bound_port}", daemon=True
        )
        self._heartbeat_thread.start()

    def stop(self) -> None:
        self._stop_event.set()
        self.force_drop_client()
        if self._server_sock is not None:
            try:
                self._server_sock.close()
            except OSError:
                pass
            self._server_sock = None
        if self._accept_thread is not None:
            self._accept_thread.join(timeout=2.0)
        if self._heartbeat_thread is not None:
            self._heartbeat_thread.join(timeout=2.0)

    def force_drop_client(self) -> None:
        """Abruptly drop the active client socket (useful for recovery tests)."""
        with self._client_lock:
            sock = self._client_sock
            self._client_sock = None
        if sock is not None:
            try:
                sock.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass
            try:
                sock.close()
            except OSError:
                pass
        self._session.on_transport_disconnected()

    def _send_bytes(self, data: bytes) -> None:
        with self._client_lock:
            sock = self._client_sock
            if sock is None:
                return
            try:
                sock.sendall(data)
            except OSError:
                pass

    def _handle_session_disconnect(self, _reason: str) -> None:
        self.force_drop_client()

    def _accept_loop(self) -> None:
        assert self._server_sock is not None
        while not self._stop_event.is_set():
            try:
                conn, _addr = self._server_sock.accept()
            except socket.timeout:
                continue
            except OSError:
                break

            if self._ssl_ctx is not None:
                try:
                    conn = self._ssl_ctx.wrap_socket(conn, server_side=True)
                except (ssl.SSLError, OSError):
                    try:
                        conn.close()
                    except OSError:
                        pass
                    continue

            conn.settimeout(self._socket_timeout)
            with self._client_lock:
                old = self._client_sock
                self._client_sock = conn
            if old is not None:
                try:
                    old.close()
                except OSError:
                    pass

            self._serve_client(conn)

    def _serve_client(self, conn: socket.socket) -> None:
        framer = FixStreamFramer()
        try:
            while not self._stop_event.is_set():
                try:
                    chunk = conn.recv(4096)
                except socket.timeout:
                    continue
                except OSError:
                    break
                if not chunk:
                    break
                for frame in framer.feed(chunk):
                    self._session.on_wire_message(frame)
        finally:
            with self._client_lock:
                if self._client_sock is conn:
                    self._client_sock = None
            try:
                conn.close()
            except OSError:
                pass
            self._session.on_transport_disconnected()

    def _heartbeat_loop(self) -> None:
        while not self._stop_event.is_set():
            time.sleep(0.25)
            self._session.check_heartbeat()


class FixTcpInitiator:
    """Local TCP/TLS FIX initiator transport decoupled from FixSessionEngine."""

    def __init__(
        self,
        host: str,
        port: int,
        session: FixSessionEngine,
        tls_config: Optional[TlsConfig] = None,
        socket_timeout_sec: float = 0.25,
    ) -> None:
        self._host = host
        self._port = port
        self._session = session
        self._tls_config = tls_config or TlsConfig(enabled=False)
        self._socket_timeout = socket_timeout_sec
        self._sock: Optional[socket.socket] = None
        self._sock_lock = threading.Lock()
        self._stop_event = threading.Event()
        self._reader_thread: Optional[threading.Thread] = None
        self._heartbeat_thread: Optional[threading.Thread] = None

        self._session.set_send_handler(self._send_bytes)
        self._session.set_disconnect_handler(self._handle_session_disconnect)

    def connect(self, reset_seq_num: bool = False, logon_timeout: float = 5.0) -> bool:
        raw_sock = socket.create_connection((self._host, self._port), timeout=5.0)
        if self._tls_config.enabled:
            ssl_ctx = build_client_ssl_context(self._tls_config)
            raw_sock = ssl_ctx.wrap_socket(
                raw_sock, server_hostname=self._tls_config.server_hostname
            )
        raw_sock.settimeout(self._socket_timeout)
        with self._sock_lock:
            self._sock = raw_sock
        self._stop_event.clear()

        self._reader_thread = threading.Thread(
            target=self._read_loop, name="fix-initiator-reader", daemon=True
        )
        self._reader_thread.start()

        self._heartbeat_thread = threading.Thread(
            target=self._heartbeat_loop, name="fix-initiator-hb", daemon=True
        )
        self._heartbeat_thread.start()

        self._session.initiate_logon(reset_seq_num=reset_seq_num)
        return self._session.wait_for_logon(timeout=logon_timeout)

    def logout_and_close(self, text: str = "Normal session shutdown", timeout: float = 2.0) -> None:
        if self._session.is_logged_on:
            self._session.send_logout(text=text)
            self._session.wait_for_logout(timeout=timeout)
        self.crash_without_logout()

    def crash_without_logout(self) -> None:
        """Abruptly close socket without sending Logout to simulate process/network failure."""
        self._stop_event.set()
        with self._sock_lock:
            sock = self._sock
            self._sock = None
        if sock is not None:
            try:
                sock.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass
            try:
                sock.close()
            except OSError:
                pass
        if self._reader_thread is not None and self._reader_thread is not threading.current_thread():
            self._reader_thread.join(timeout=2.0)
        if self._heartbeat_thread is not None and self._heartbeat_thread is not threading.current_thread():
            self._heartbeat_thread.join(timeout=2.0)
        self._session.on_transport_disconnected()

    def _send_bytes(self, data: bytes) -> None:
        with self._sock_lock:
            sock = self._sock
            if sock is None:
                return
            try:
                sock.sendall(data)
            except OSError:
                pass

    def _handle_session_disconnect(self, _reason: str) -> None:
        self._stop_event.set()
        with self._sock_lock:
            sock = self._sock
            self._sock = None
        if sock is not None:
            try:
                sock.close()
            except OSError:
                pass
        self._session.on_transport_disconnected()

    def _read_loop(self) -> None:
        framer = FixStreamFramer()
        while not self._stop_event.is_set():
            with self._sock_lock:
                sock = self._sock
            if sock is None:
                break
            try:
                chunk = sock.recv(4096)
            except socket.timeout:
                continue
            except OSError:
                break
            if not chunk:
                break
            for frame in framer.feed(chunk):
                self._session.on_wire_message(frame)
        self._session.on_transport_disconnected()

    def _heartbeat_loop(self) -> None:
        while not self._stop_event.is_set():
            time.sleep(0.25)
            self._session.check_heartbeat()
