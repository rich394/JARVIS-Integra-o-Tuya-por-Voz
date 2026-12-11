from __future__ import annotations

import json
from pathlib import Path

from jarvis.tools import smart_home_tools


class FakeResponse:
    def __enter__(self):
        return self

    def __exit__(self, *_args):
        return False

    def read(self) -> bytes:
        return b'{"success": true}'


def test_control_light_envia_apenas_comando_permitido(monkeypatch, tmp_path: Path) -> None:
    token_file = tmp_path / "bridge_token.txt"
    token_file.write_text("x" * 48, encoding="ascii")
    monkeypatch.setattr(smart_home_tools, "pasta_usuario", lambda: tmp_path)
    chamadas = []

    def fake_urlopen(request, timeout):
        chamadas.append((request, timeout))
        return FakeResponse()

    monkeypatch.setattr(smart_home_tools.urllib.request, "urlopen", fake_urlopen)
    tool = smart_home_tools.SmartHomeTools()
    assert tool.control_light("acenda") == "Luz ligada."
    request, timeout = chamadas[0]
    assert request.full_url.endswith("/api/commands")
    assert request.get_header("Authorization") == "Bearer " + "x" * 48
    assert json.loads(request.data.decode("utf-8")) == {"action": "on"}
    assert timeout == 52


def test_control_light_recusa_argumento_arbitrario(monkeypatch, tmp_path: Path) -> None:
    monkeypatch.setattr(smart_home_tools, "pasta_usuario", lambda: tmp_path)
    tool = smart_home_tools.SmartHomeTools()
    assert "informe ligar ou desligar" in tool.control_light("reinicie o computador")
