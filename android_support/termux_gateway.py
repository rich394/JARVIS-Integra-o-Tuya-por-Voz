"""Gateway local do Termux para o painel Android.

Executa no celular, independentemente do PC: Tuya (luz) e Wake-on-LAN continuam disponiveis
com o PC desligado; mensagens de IA sao encaminhadas ao servidor JARVIS no Windows.
Somente Python padrao; nao instala dependencias de terceiros.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import os
import re
import socket
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

BASE_DIR = Path(__file__).resolve().parent
CONFIG_PATH = Path(os.environ.get("JARVIS_GATEWAY_CONFIG", BASE_DIR / "jarvis_gateway.json"))
MAX_BODY_BYTES = 8192
ALLOWED_TUYA_ENDPOINTS = {
    "https://openapi-ueaz.tuyaus.com",  # Eastern America
    "https://openapi.tuyaus.com",  # Western America
    "https://openapi.tuyaeu.com",  # Central Europe
    "https://openapi-weaz.tuyaeu.com",  # Western Europe
    "https://openapi.tuyacn.com",  # China
    "https://openapi.tuyain.com",  # India
}


class GatewayError(RuntimeError):
    pass


def load_config() -> dict[str, Any]:
    if not CONFIG_PATH.is_file():
        raise GatewayError(
            f"Configuracao nao encontrada: {CONFIG_PATH}. "
            "Copie jarvis_gateway.example.json para jarvis_gateway.json e preencha os campos."
        )
    try:
        config = json.loads(CONFIG_PATH.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise GatewayError("Nao foi possivel ler jarvis_gateway.json.") from exc
    if not isinstance(config, dict):
        raise GatewayError("A configuracao precisa ser um objeto JSON.")
    return config


def _tuya_error(response: Any) -> str:
    if isinstance(response, dict):
        code = response.get("code", "")
        message = response.get("msg", "erro sem descricao")
        return f"Tuya recusou a requisicao (codigo {code}): {message}"
    return "Resposta inesperada da Tuya."


class TuyaCloudClient:
    """Cliente minimo Tuya Cloud com HMAC-SHA256 e cache do access token."""

    def __init__(self, config: dict[str, Any]) -> None:
        self.client_id = str(config.get("client_id", "")).strip()
        self.client_secret = str(config.get("client_secret", "")).strip()
        self.device_id = str(config.get("device_id", "")).strip()
        self.endpoint = str(config.get("endpoint", "")).strip().rstrip("/")
        if self.endpoint not in ALLOWED_TUYA_ENDPOINTS:
            raise GatewayError("Endpoint Tuya invalido. Confira o Data Center do projeto.")
        if not self.client_id or not self.client_secret or not self.device_id:
            raise GatewayError("Preencha client_id, client_secret e device_id no arquivo local.")
        self._access_token = ""
        self._token_deadline = 0.0
        self._switch_code_cache = ""

    @staticmethod
    def _body_bytes(body: dict[str, Any] | None) -> bytes:
        if body is None:
            return b""
        return json.dumps(body, ensure_ascii=False, separators=(",", ":")).encode("utf-8")

    def _raw_request(
        self, method: str, path: str, body: dict[str, Any] | None = None, token: str = ""
    ) -> dict[str, Any]:
        body_bytes = self._body_bytes(body)
        timestamp = str(int(time.time() * 1000))
        nonce = uuid.uuid4().hex
        content_hash = hashlib.sha256(body_bytes).hexdigest()
        string_to_sign = f"{method.upper()}\n{content_hash}\n\n{path}"
        if token:
            sign_source = self.client_id + token + timestamp + nonce + string_to_sign
        else:
            sign_source = self.client_id + timestamp + nonce + string_to_sign
        signature = (
            hmac.new(
                self.client_secret.encode("utf-8"),
                sign_source.encode("utf-8"),
                hashlib.sha256,
            )
            .hexdigest()
            .upper()
        )
        headers = {
            "client_id": self.client_id,
            "sign": signature,
            "t": timestamp,
            "sign_method": "HMAC-SHA256",
            "nonce": nonce,
            "Content-Type": "application/json",
        }
        if token:
            headers["access_token"] = token
        request = urllib.request.Request(
            self.endpoint + path,
            data=body_bytes if method.upper() != "GET" else None,
            headers=headers,
            method=method.upper(),
        )
        try:
            with urllib.request.urlopen(request, timeout=12) as response:
                result = json.loads(response.read().decode("utf-8"))
        except urllib.error.HTTPError as exc:
            # Nao repassa headers, assinatura, client_secret nem corpo sensivel.
            try:
                details = json.loads(exc.read().decode("utf-8"))
            except Exception:
                details = None
            message = _tuya_error(details) if details else f"Tuya HTTP {exc.code}."
            raise GatewayError(message) from exc
        except (urllib.error.URLError, TimeoutError, OSError) as exc:
            raise GatewayError("Nao foi possivel conectar ao servico Tuya.") from exc
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise GatewayError("A Tuya retornou uma resposta invalida.") from exc
        if not isinstance(result, dict) or result.get("success") is not True:
            raise GatewayError(_tuya_error(result))
        return result

    def _token(self) -> str:
        if self._access_token and time.time() < self._token_deadline:
            return self._access_token
        response = self._raw_request("GET", "/v1.0/token?grant_type=1")
        result = response.get("result")
        if not isinstance(result, dict) or not result.get("access_token"):
            raise GatewayError("A Tuya nao retornou o access token.")
        self._access_token = str(result["access_token"])
        expires_in = int(result.get("expire_time", 7200))
        self._token_deadline = time.time() + max(60, expires_in - 90)
        return self._access_token

    def _api(self, method: str, path: str, body: dict[str, Any] | None = None) -> Any:
        response = self._raw_request(method, path, body, self._token())
        return response.get("result")

    def _switch_code(self) -> str:
        if self._switch_code_cache:
            return self._switch_code_cache
        path = f"/v1.0/devices/{urllib.parse.quote(self.device_id, safe='')}/functions"
        result = self._api("GET", path)
        functions = result.get("functions", []) if isinstance(result, dict) else []
        if not isinstance(functions, list):
            raise GatewayError("A lista de funcoes do dispositivo veio em formato inesperado.")
        candidates = [
            item
            for item in functions
            if isinstance(item, dict)
            and str(item.get("type", "")).lower() == "boolean"
            and str(item.get("code", "")).startswith("switch")
        ]
        candidates.sort(
            key=lambda item: (
                str(item.get("code")) != "switch_1",
                str(item.get("code")),
            )
        )
        if not candidates:
            raise GatewayError("Nao encontrei um comando Booleano de interruptor para essa luz.")
        self._switch_code_cache = str(candidates[0]["code"])
        return self._switch_code_cache

    def status(self) -> dict[str, Any]:
        device_id = urllib.parse.quote(self.device_id, safe="")
        result = self._api("GET", f"/v1.0/devices/{device_id}/status")
        switch_code = self._switch_code()
        if not isinstance(result, list):
            raise GatewayError("O status da luz veio em formato inesperado.")
        state = None
        for item in result:
            if isinstance(item, dict) and item.get("code") == switch_code:
                value = item.get("value")
                state = value if isinstance(value, bool) else None
                break
        return {"online": True, "state": state, "code": switch_code}

    def set_power(self, on: bool) -> dict[str, Any]:
        device_id = urllib.parse.quote(self.device_id, safe="")
        code = self._switch_code()
        result = self._api(
            "POST",
            f"/v1.0/devices/{device_id}/commands",
            {"commands": [{"code": code, "value": bool(on)}]},
        )
        if result is not True:
            raise GatewayError("A Tuya nao confirmou o comando da luz.")
        return {"success": True, "requested_state": "on" if on else "off", "code": code}


def wake_on_lan(mac: str, broadcast: str = "255.255.255.255", port: int = 9) -> None:
    compact = re.sub(r"[^0-9A-Fa-f]", "", mac)
    if not re.fullmatch(r"[0-9A-Fa-f]{12}", compact):
        raise GatewayError("MAC address invalido. Use o MAC Ethernet do PC.")
    if not 1 <= int(port) <= 65535:
        raise GatewayError("Porta Wake-on-LAN invalida.")
    address = bytes.fromhex(compact)
    packet = b"\xff" * 6 + address * 16
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)
            sock.sendto(packet, (broadcast, int(port)))
    except OSError as exc:
        raise GatewayError("Nao consegui enviar o pacote Wake-on-LAN.") from exc


def _call_pc(
    config: dict[str, Any],
    method: str,
    path: str,
    body: dict[str, Any] | None = None,
    timeout_s: float = 60,
) -> dict[str, Any]:
    base = str(config.get("pc_bridge_url", "")).rstrip("/")
    token = str(config.get("pc_bridge_token", ""))
    if not base.startswith("http://") or not token:
        raise GatewayError(
            "Configure pc_bridge_url e pc_bridge_token quando a ponte Windows estiver pronta."
        )
    data = json.dumps(body, ensure_ascii=False).encode("utf-8") if body is not None else None
    request = urllib.request.Request(
        base + path,
        data=data,
        headers={"Authorization": f"Bearer {token}", "Content-Type": "application/json"},
        method=method,
    )
    try:
        with urllib.request.urlopen(request, timeout=timeout_s) as response:
            payload = json.loads(response.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        if exc.code in (401, 403):
            raise GatewayError("O token da ponte Windows foi recusado.") from exc
        raise GatewayError(f"A ponte Windows respondeu HTTP {exc.code}.") from exc
    except (urllib.error.URLError, TimeoutError, OSError) as exc:
        raise GatewayError("PC offline ou ponte Windows indisponivel.") from exc
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise GatewayError("Resposta invalida da ponte Windows.") from exc
    if not isinstance(payload, dict):
        raise GatewayError("Resposta inesperada da ponte Windows.")
    return payload


def create_handler(config: dict[str, Any]):
    tuya_cfg = config.get("tuya", {})
    tuya = (
        TuyaCloudClient(tuya_cfg)
        if isinstance(tuya_cfg, dict) and tuya_cfg.get("client_id")
        else None
    )
    origins = set(config.get("allowed_origins", ["http://127.0.0.1:8080", "http://localhost:8080"]))

    class Handler(BaseHTTPRequestHandler):
        server_version = "JarvisTermuxGateway"
        sys_version = ""

        def log_message(self, _format: str, *_args: object) -> None:
            # Nao registra comandos, cabecalhos, Access Secret nem tokens.
            return

        def _send(self, status: int, payload: dict[str, Any]) -> None:
            data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(data)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            origin = self.headers.get("Origin", "").rstrip("/")
            if origin and origin in origins:
                self.send_header("Access-Control-Allow-Origin", origin)
                self.send_header("Vary", "Origin")
                self.send_header("Access-Control-Allow-Methods", "GET, POST, OPTIONS")
                self.send_header("Access-Control-Allow-Headers", "Content-Type")
                self.send_header("Access-Control-Max-Age", "600")
            self.end_headers()
            self.wfile.write(data)

        def _origin_ok(self) -> bool:
            origin = self.headers.get("Origin")
            return not origin or origin.rstrip("/") in origins

        def _json_body(self) -> dict[str, Any]:
            length = int(self.headers.get("Content-Length", "0"))
            if length < 1 or length > MAX_BODY_BYTES:
                raise GatewayError("Corpo JSON vazio ou grande demais.")
            body = json.loads(self.rfile.read(length).decode("utf-8"))
            if not isinstance(body, dict):
                raise GatewayError("O corpo precisa ser um objeto JSON.")
            return body

        def do_OPTIONS(self) -> None:  # noqa: N802
            if not self._origin_ok():
                self._send(403, {"error": "origem nao autorizada"})
                return
            self.send_response(204)
            self.send_header("Content-Length", "0")
            origin = self.headers.get("Origin", "").rstrip("/")
            if origin and origin in origins:
                self.send_header("Access-Control-Allow-Origin", origin)
                self.send_header("Vary", "Origin")
                self.send_header("Access-Control-Allow-Methods", "GET, POST, OPTIONS")
                self.send_header("Access-Control-Allow-Headers", "Content-Type")
                self.send_header("Access-Control-Max-Age", "600")
            self.end_headers()

        def do_GET(self) -> None:  # noqa: N802
            if not self._origin_ok():
                self._send(403, {"error": "origem nao autorizada"})
                return
            path = self.path.split("?", 1)[0]
            try:
                if path == "/health":
                    self._send(200, {"ok": True, "service": "jarvis-termux-gateway"})
                elif path == "/api/status":
                    try:
                        pc = _call_pc(config, "GET", "/api/status")
                        self._send(
                            200,
                            {
                                "pc": pc.get("pc", "online"),
                                "assistant": pc.get("assistant", "unknown"),
                            },
                        )
                    except GatewayError:
                        self._send(200, {"pc": "offline", "assistant": "offline"})
                elif path == "/api/permissions":
                    self._send(200, _call_pc(config, "GET", "/api/permissions"))
                elif path == "/api/light":
                    if tuya is None:
                        raise GatewayError(
                            "Configure os dados Tuya no arquivo jarvis_gateway.json."
                        )
                    self._send(200, tuya.status())
                else:
                    self._send(404, {"error": "rota nao encontrada"})
            except GatewayError as exc:
                self._send(502, {"error": str(exc)})

        def do_POST(self) -> None:  # noqa: N802
            if not self._origin_ok():
                self._send(403, {"error": "origem nao autorizada"})
                return
            path = self.path.split("?", 1)[0]
            try:
                body = self._json_body()
                if path == "/api/light":
                    if tuya is None:
                        raise GatewayError(
                            "Configure os dados Tuya no arquivo jarvis_gateway.json."
                        )
                    action = body.get("action")
                    if action not in ("on", "off"):
                        raise GatewayError("action precisa ser 'on' ou 'off'.")
                    self._send(200, tuya.set_power(action == "on"))
                elif path == "/api/wake":
                    wol = config.get("wake_on_lan", {})
                    if not isinstance(wol, dict):
                        raise GatewayError("Configuracao Wake-on-LAN invalida.")
                    wake_on_lan(
                        str(wol.get("mac", "")),
                        str(wol.get("broadcast", "255.255.255.255")),
                        int(wol.get("port", 9)),
                    )
                    self._send(200, {"success": True, "message": "pacote Wake-on-LAN enviado"})
                elif path == "/api/permissions":
                    permissions = body.get("permissions")
                    if not isinstance(permissions, dict):
                        raise GatewayError("permissions precisa ser um objeto.")
                    self._send(
                        200,
                        _call_pc(config, "POST", "/api/permissions", {"permissions": permissions}),
                    )
                elif path == "/api/chat":
                    message = body.get("message")
                    if not isinstance(message, str) or not message.strip() or len(message) > 2000:
                        raise GatewayError("message precisa ter de 1 a 2000 caracteres.")
                    self._send(
                        200,
                        _call_pc(config, "POST", "/api/chat", {"message": message.strip()}),
                    )
                else:
                    self._send(404, {"error": "rota nao encontrada"})
            except (GatewayError, ValueError, json.JSONDecodeError, UnicodeDecodeError) as exc:
                self._send(400, {"error": str(exc)})

    if tuya is not None and config.get("pc_bridge_url") and config.get("pc_bridge_token"):

        def poll_commands() -> None:
            while True:
                try:
                    response = _call_pc(config, "GET", "/api/commands/next", timeout_s=6)
                    command = response.get("command")
                    if not isinstance(command, dict):
                        time.sleep(1)
                        continue
                    command_id = command.get("id")
                    action = command.get("action")
                    if (
                        not isinstance(command_id, str)
                        or len(command_id) != 32
                        or action not in ("on", "off")
                    ):
                        continue
                    try:
                        result = tuya.set_power(action == "on")
                        payload = {
                            "id": command_id,
                            "success": result.get("success") is True,
                            "state": (
                                result.get("state")
                                if isinstance(result.get("state"), bool)
                                else action == "on"
                            ),
                            "error": "",
                        }
                    except GatewayError as exc:
                        payload = {
                            "id": command_id,
                            "success": False,
                            "state": None,
                            "error": str(exc),
                        }
                    _call_pc(config, "POST", "/api/commands/result", payload, timeout_s=8)
                except GatewayError:
                    time.sleep(3)
                except Exception:
                    time.sleep(3)

        threading.Thread(target=poll_commands, name="jarvis-tuya-poller", daemon=True).start()

    return Handler


def main() -> None:
    config = load_config()
    host = str(config.get("listen_host", "127.0.0.1"))
    port = int(config.get("listen_port", 8081))
    if host not in ("127.0.0.1", "localhost"):
        raise GatewayError("Por seguranca, o gateway do celular deve escutar somente em 127.0.0.1.")
    if not 1024 <= port <= 65535:
        raise GatewayError("listen_port precisa estar entre 1024 e 65535.")
    server = ThreadingHTTPServer((host, port), create_handler(config))
    print(f"JARVIS Gateway ativo em http://{host}:{port}")
    print("Endpoints: /health, /api/status, /api/permissions, /api/light, /api/wake, /api/chat")
    print("Ponte de comandos do PC: ativa quando pc_bridge_url/token e Tuya estao configurados.")
    print("Mantenha esta sessao do Termux aberta; Ctrl+C encerra.")
    try:
        server.serve_forever(poll_interval=0.5)
    except KeyboardInterrupt:
        print("\nGateway encerrado.")
    finally:
        server.server_close()


if __name__ == "__main__":
    try:
        main()
    except GatewayError as exc:
        raise SystemExit(f"JARVIS Gateway: {exc}") from exc
