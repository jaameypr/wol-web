import socket
import threading

from app.status import is_online


def test_is_online_true_for_listening_port():
    srv = socket.socket()
    srv.bind(("127.0.0.1", 0))
    srv.listen(1)
    port = srv.getsockname()[1]
    threading.Thread(target=lambda: srv.accept(), daemon=True).start()
    try:
        assert is_online("127.0.0.1", port, timeout=1.0) is True
    finally:
        srv.close()


def test_is_online_false_for_closed_port():
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()
    assert is_online("127.0.0.1", port, timeout=0.5) is False


def test_is_online_false_for_invalid_host():
    assert is_online("256.1.1.1", 3389, timeout=0.5) is False
