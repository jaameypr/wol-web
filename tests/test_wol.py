import socket

import pytest

from app.wol import build_magic_packet, normalize_mac, send_magic_packet


@pytest.mark.parametrize("raw", ["AA:BB:CC:DD:EE:FF", "aa-bb-cc-dd-ee-ff", " AA-bb:CC-dd:EE-ff ", "aabbccddeeff"])
def test_normalize_mac_accepts_variants(raw):
    assert normalize_mac(raw) == "aa:bb:cc:dd:ee:ff"


@pytest.mark.parametrize("raw", ["aa:bb:cc:dd:ee", "gg:bb:cc:dd:ee:ff", "", "aa:bb:cc:dd:ee:ff:00", "aa.bb.cc.dd.ee.ff"])
def test_normalize_mac_rejects_invalid(raw):
    with pytest.raises(ValueError):
        normalize_mac(raw)


def test_build_magic_packet_layout():
    pkt = build_magic_packet("01:23:45:67:89:ab")
    assert len(pkt) == 102
    assert pkt[:6] == b"\xff" * 6
    assert pkt[6:] == bytes.fromhex("0123456789ab") * 16


def test_send_magic_packet_sends_three_times_to_both_ports():
    sent, opts, sleeps = [], [], []

    class FakeSock:
        def setsockopt(self, *a):
            opts.append(a)

        def sendto(self, data, addr):
            sent.append((data, addr))

        def close(self):
            pass

    n = send_magic_packet("01:23:45:67:89:ab", "192.168.1.255", sock_factory=FakeSock, sleep=sleeps.append)
    assert n == 6 and len(sent) == 6
    assert {addr for _, addr in sent} == {("192.168.1.255", 9), ("192.168.1.255", 7)}
    assert all(len(d) == 102 for d, _ in sent)
    assert any(a[1] == socket.SO_BROADCAST for a in opts)
    assert sleeps == [0.2, 0.2]  # nur zwischen den Wiederholungen, nicht danach
