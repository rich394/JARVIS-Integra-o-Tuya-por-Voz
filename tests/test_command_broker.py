from __future__ import annotations

import threading

from jarvis.command_broker import CommandBroker


def test_comando_e_entregue_e_aguarda_confirmacao() -> None:
    broker = CommandBroker(timeout_s=1)
    resultado: list[dict] = []

    def enviar() -> None:
        resultado.append(broker.submit("on"))

    thread = threading.Thread(target=enviar)
    thread.start()
    comando = None
    for _ in range(100):
        comando = broker.take()
        if comando:
            break
        threading.Event().wait(0.005)
    assert comando is not None and comando["action"] == "on"
    assert broker.complete(comando["id"], {"success": True, "state": True})
    thread.join(timeout=1)
    assert resultado == [{"success": True, "state": True}]


def test_acao_invalida_nao_entra_na_fila() -> None:
    broker = CommandBroker(timeout_s=0.01)
    assert broker.submit("restart")["success"] is False
    assert broker.take() is None


def test_comando_expirado_nao_pode_ser_confirmado() -> None:
    broker = CommandBroker(timeout_s=0.01)
    resultado: list[dict] = []
    thread = threading.Thread(target=lambda: resultado.append(broker.submit("off")))
    thread.start()
    thread.join(timeout=1)
    assert resultado and resultado[0]["success"] is False
    comando = broker.take()
    assert comando is None
