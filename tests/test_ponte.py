"""Testes da ponte local sem Gemini e sem acessar a rede externa."""

from __future__ import annotations

import json
import threading
import urllib.error
import urllib.request

from jarvis.command_broker import CommandBroker
from jarvis.ponte import create_server


class FakeAssistant:
    def __init__(self) -> None:
        self.messages: list[str] = []

    def ask(self, text: str) -> str:
        self.messages.append(text)
        return f"Recebi: {text}"


def _request(server, path: str, *, method: str = "GET", token: str = "", body: dict | None = None):
    address, port = server.server_address
    data = json.dumps(body).encode() if body is not None else None
    headers = {"Authorization": f"Bearer {token}"} if token else {}
    if data is not None:
        headers["Content-Type"] = "application/json"
    request = urllib.request.Request(
        f"http://{address}:{port}{path}", data=data, headers=headers, method=method
    )
    try:
        with urllib.request.urlopen(request, timeout=3) as response:
            return response.status, json.loads(response.read().decode())
    except urllib.error.HTTPError as error:
        return error.code, json.loads(error.read().decode())


def test_ponte_responde_health_sem_expor_dados() -> None:
    assistant = FakeAssistant()
    server = create_server(assistant, "a" * 48, "127.0.0.1", 0, frozenset())
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        status, result = _request(server, "/health")
        assert status == 200
        assert result == {"ok": True, "service": "jarvis-bridge"}
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=2)


def test_ponte_exige_token_para_status_e_chat() -> None:
    assistant = FakeAssistant()
    server = create_server(assistant, "b" * 48, "127.0.0.1", 0, frozenset())
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        status, result = _request(server, "/api/status")
        assert status == 401 and result["error"] == "nao autorizado"
        status, result = _request(server, "/api/chat", method="POST", body={"message": "oi"})
        assert status == 401 and assistant.messages == []
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=2)


def test_ponte_chat_envia_texto_ao_assistente() -> None:
    assistant = FakeAssistant()
    token = "c" * 48
    server = create_server(assistant, token, "127.0.0.1", 0, frozenset())
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        status, result = _request(
            server, "/api/chat", method="POST", token=token, body={"message": "ligue a luz"}
        )
        assert status == 200
        assert result["reply"] == "Recebi: ligue a luz"
        assert assistant.messages == ["ligue a luz"]
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=2)


def test_ponte_recusa_origem_nao_autorizada() -> None:
    assistant = FakeAssistant()
    token = "d" * 48
    server = create_server(assistant, token, "127.0.0.1", 0, frozenset({"http://localhost:8080"}))
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        address, port = server.server_address
        request = urllib.request.Request(
            f"http://{address}:{port}/api/status",
            headers={"Authorization": f"Bearer {token}", "Origin": "http://evil.example"},
        )
        try:
            urllib.request.urlopen(request, timeout=3)
            raise AssertionError("a origem deveria ser recusada")
        except urllib.error.HTTPError as error:
            assert error.code == 403
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=2)


def test_ponte_entrega_comando_de_luz_e_exige_token() -> None:
    assistant = FakeAssistant()
    token = "f" * 48
    broker = CommandBroker(timeout_s=1)
    server = create_server(assistant, token, "127.0.0.1", 0, frozenset(), command_broker=broker)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()

    def celular() -> None:
        command = None
        for _ in range(100):
            command = broker.take()
            if command:
                break
            threading.Event().wait(0.005)
        if command:
            broker.complete(command["id"], {"success": True, "state": True})

    worker = threading.Thread(target=celular, daemon=True)
    worker.start()
    try:
        status, result = _request(server, "/api/commands/next")
        assert status == 401
        status, result = _request(
            server,
            "/api/commands",
            method="POST",
            token=token,
            body={"action": "on"},
        )
        assert status == 200 and result == {"success": True, "state": True}
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=2)
        worker.join(timeout=2)



def test_ponte_atualiza_permissao_legacy_sem_liberar_casa_inteligente(monkeypatch) -> None:
    from jarvis.ui import preferencias

    assistant = FakeAssistant()
    token = "g" * 48
    legacy = {
        "arquivos": "ler",
        "apps": False,
        "internet": False,
        "email": False,
        "outros_drives": False,
    }
    saved: list[dict] = []
    monkeypatch.setattr(
        preferencias,
        "salvar_permissoes",
        lambda value: saved.append(value) is None,
    )
    monkeypatch.setattr(preferencias, "carregar_permissoes", lambda: legacy)
    server = create_server(assistant, token, "127.0.0.1", 0, frozenset())
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        status, result = _request(
            server,
            "/api/permissions",
            method="POST",
            token=token,
            body={"permissions": legacy},
        )
        assert status == 200 and result["success"] is True
        assert saved == [{**legacy, "casa_inteligente": False}]
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=2)


def test_ponte_exige_token_forte() -> None:
    try:
        create_server(FakeAssistant(), "curto", "127.0.0.1", 0, frozenset())
    except ValueError as error:
        assert "40 caracteres" in str(error)
    else:
        raise AssertionError("token fraco deveria ser recusado")


def test_ponte_expõe_permissoes_com_token_e_valida_alteracao(monkeypatch) -> None:
    from jarvis.ui import preferencias

    assistant = FakeAssistant()
    token = "e" * 48
    desired = {
        "arquivos": "ler",
        "apps": True,
        "internet": False,
        "email": False,
        "outros_drives": False,
        "casa_inteligente": False,
    }
    saved: list[dict] = []
    monkeypatch.setattr(preferencias, "carregar_permissoes", lambda: desired)
    monkeypatch.setattr(
        preferencias,
        "salvar_permissoes",
        lambda value: saved.append(value) is None and value == desired,
    )
    server = create_server(assistant, token, "127.0.0.1", 0, frozenset())
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        status, result = _request(server, "/api/permissions", token=token)
        assert status == 200 and result["permissions"] == desired
        status, result = _request(
            server,
            "/api/permissions",
            method="POST",
            token=token,
            body={"permissions": desired},
        )
        assert status == 200 and result["success"] is True
        assert saved == [desired]
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=2)
