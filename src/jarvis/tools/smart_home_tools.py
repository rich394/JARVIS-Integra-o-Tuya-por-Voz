"""Ferramenta de voz para controlar a luz pelo gateway Android autenticado."""

from __future__ import annotations

import json
import os
import urllib.error
import urllib.request

from jarvis.armazenamento import pasta_usuario


class SmartHomeTools:
    TOOL_NAMES = ("control_light",)

    def __init__(self) -> None:
        self.token_path = pasta_usuario() / "bridge_token.txt"
        self.host = os.getenv("JARVIS_BRIDGE_CLIENT_HOST", "127.0.0.1")
        try:
            self.port = int(os.getenv("JARVIS_BRIDGE_PORT", "8765"))
        except ValueError:
            self.port = 8765

    def control_light(self, action: str) -> str:
        """Liga ou desliga a lâmpada Tuya conectada ao gateway Android. Use on/off."""
        action = action.strip().lower() if isinstance(action, str) else ""
        action = {
            "ligar": "on",
            "ligue": "on",
            "acender": "on",
            "acenda": "on",
            "on": "on",
            "desligar": "off",
            "desligue": "off",
            "apagar": "off",
            "apague": "off",
            "off": "off",
        }.get(action, "")
        if action not in ("on", "off"):
            return "Não executei: informe ligar ou desligar a luz."
        try:
            token = self.token_path.read_text(encoding="ascii").strip()
        except (OSError, UnicodeError):
            return "A ponte segura do JARVIS ainda não foi configurada. Inicie o modo ponte no PC."
        if len(token) < 40 or not 1024 <= self.port <= 65535:
            return "A configuração segura da ponte está inválida."
        body = json.dumps({"action": action}).encode("utf-8")
        request = urllib.request.Request(
            f"http://{self.host}:{self.port}/api/commands",
            data=body,
            headers={"Authorization": f"Bearer {token}", "Content-Type": "application/json"},
            method="POST",
        )
        try:
            with urllib.request.urlopen(request, timeout=52) as response:
                result = json.loads(response.read().decode("utf-8"))
        except urllib.error.HTTPError as exc:
            if exc.code in (401, 403):
                return "A ponte recusou a autenticação. Confira a configuração do gateway."
            return f"Não consegui controlar a luz: a ponte respondeu HTTP {exc.code}."
        except (urllib.error.URLError, TimeoutError, OSError):
            return "Não consegui alcançar a ponte do JARVIS. Confira se o modo ponte está aberto."
        except (UnicodeDecodeError, json.JSONDecodeError):
            return "A ponte retornou uma resposta inválida."
        if not isinstance(result, dict) or result.get("success") is not True:
            error = (
                result.get("error", "o celular não confirmou a ação")
                if isinstance(result, dict)
                else "resposta inválida"
            )
            return f"Não consegui {'ligar' if action == 'on' else 'desligar'} a luz: {error}"
        return "Luz ligada." if action == "on" else "Luz desligada."
