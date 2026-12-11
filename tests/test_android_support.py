"""Testes locais dos utilitarios do gateway Android/Termux."""

from __future__ import annotations

import socket

from android_support.termux_gateway import GatewayError, TuyaCloudClient, wake_on_lan


def test_wake_on_lan_monta_magic_packet(monkeypatch) -> None:
    sent: list[tuple[bytes, tuple[str, int]]] = []

    class FakeSocket:
        def __enter__(self):
            return self

        def __exit__(self, *_args):
            return False

        def setsockopt(self, *_args):
            pass

        def sendto(self, packet: bytes, destination: tuple[str, int]) -> None:
            sent.append((packet, destination))

    monkeypatch.setattr(socket, "socket", lambda *_args: FakeSocket())
    wake_on_lan("AA-BB-CC-DD-EE-FF", "192.168.1.255", 9)
    assert len(sent) == 1
    packet, destination = sent[0]
    assert len(packet) == 102
    assert packet[:6] == b"\xff" * 6
    assert packet[6:] == bytes.fromhex("AABBCCDDEEFF") * 16
    assert destination == ("192.168.1.255", 9)


def test_wake_on_lan_recusa_mac_invalido() -> None:
    try:
        wake_on_lan("not-a-mac")
    except GatewayError as error:
        assert "MAC address invalido" in str(error)
    else:
        raise AssertionError("deveria recusar MAC invalido")


def test_tuya_endpoint_so_aceita_data_centers_conhecidos() -> None:
    try:
        TuyaCloudClient(
            {
                "endpoint": "https://attacker.example",
                "client_id": "a",
                "client_secret": "b",
                "device_id": "c",
            }
        )
    except GatewayError as error:
        assert "Endpoint Tuya invalido" in str(error)
    else:
        raise AssertionError("endpoint arbitrario deveria ser recusado")


def test_tuya_switch_code_escolhe_comando_booleano_switch_1() -> None:
    client = TuyaCloudClient(
        {
            "endpoint": "https://openapi-ueaz.tuyaus.com",
            "client_id": "client",
            "client_secret": "secret",
            "device_id": "device",
        }
    )
    client._api = lambda *_args, **_kwargs: {
        "functions": [
            {"code": "countdown_1", "type": "Integer"},
            {"code": "switch_1", "type": "Boolean"},
        ]
    }
    assert client._switch_code() == "switch_1"
