"""Ponte HTTP local para o painel Android conversar com o Jarvis do Windows.

A ponte nao expoe ferramentas diretamente. Cada mensagem passa pelo TextAssistant e pelo
ToolRegistry originais, portanto as permissoes atuais continuam sendo verificadas. O token e
criado localmente e guardado na pasta privada de dados do usuario.
"""

from __future__ import annotations

import hmac
import json
import logging
import os
import secrets
import socket
import threading
import time
from collections import defaultdict, deque
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from jarvis.armazenamento import pasta_usuario
from jarvis.command_broker import CommandBroker

logger = logging.getLogger(__name__)

TOKEN_FILE = "bridge_token.txt"
DEFAULT_HOST = "0.0.0.0"
DEFAULT_PORT = 8765
MAX_BODY_BYTES = 8192
MAX_MESSAGE_CHARS = 2000
RATE_LIMIT_REQUESTS = 15
RATE_LIMIT_WINDOW_S = 60


class AssistantService:
    """Serializa pedidos e protege o TextAssistant, que mantem um historico unico."""

    def __init__(self, assistant: Any) -> None:
        self.assistant = assistant
        self._lock = threading.Lock()
        self._state_lock = threading.Lock()
        self._thinking = False

    @property
    def state(self) -> str:
        with self._state_lock:
            return "thinking" if self._thinking else "ready"

    def ask(self, message: str) -> str | None:
        if not self._lock.acquire(blocking=False):
            return None
        with self._state_lock:
            self._thinking = True
        try:
            return self.assistant.ask(message)
        finally:
            with self._state_lock:
                self._thinking = False
            self._lock.release()


def _read_or_create_token(token_path: Path) -> tuple[str, bool]:
    """Le token existente ou cria um token aleatorio de 256 bits sem sobrescrever arquivo."""
    token_path.parent.mkdir(parents=True, exist_ok=True)
    try:
        token = token_path.read_text(encoding="ascii").strip()
        if len(token) >= 40:
            return token, False
    except FileNotFoundError:
        pass
    except (OSError, UnicodeError) as exc:
        raise RuntimeError(f"Nao foi possivel ler o arquivo de seguranca {token_path}") from exc

    token = secrets.token_urlsafe(32)
    try:
        with token_path.open("x", encoding="ascii", newline="\n") as stream:
            stream.write(token + "\n")
    except FileExistsError:
        # Outra instancia criou o arquivo ao mesmo tempo; use o token que venceu a disputa.
        token = token_path.read_text(encoding="ascii").strip()
        if len(token) < 40:
            raise RuntimeError("O arquivo de token da ponte esta invalido.") from None
        return token, False
    except OSError as exc:
        raise RuntimeError(f"Nao foi possivel criar o arquivo de seguranca {token_path}") from exc

    try:
        if os.name != "nt":
            token_path.chmod(0o600)
    except OSError:
        logger.warning("nao consegui restringir as permissoes do arquivo de token")
    return token, True


def _allowed_origins() -> frozenset[str]:
    raw = os.getenv(
        "JARVIS_BRIDGE_ALLOWED_ORIGINS",
        "http://127.0.0.1:8080,http://localhost:8080",
    )
    return frozenset(item.strip().rstrip("/") for item in raw.split(",") if item.strip())


def _lan_ipv4_addresses() -> list[str]:
    found: set[str] = set()
    try:
        for item in socket.getaddrinfo(socket.gethostname(), None, socket.AF_INET):
            address = item[4][0]
            if not address.startswith("127."):
                found.add(address)
    except OSError:
        pass
    return sorted(found)


class _RateLimiter:
    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._hits: dict[str, deque[float]] = defaultdict(deque)

    def allowed(self, address: str) -> bool:
        now = time.monotonic()
        with self._lock:
            hits = self._hits[address]
            while hits and now - hits[0] > RATE_LIMIT_WINDOW_S:
                hits.popleft()
            if len(hits) >= RATE_LIMIT_REQUESTS:
                return False
            hits.append(now)
            # Limpa entradas antigas para nao acumular IPs para sempre.
            if len(self._hits) > 128:
                for ip in list(self._hits):
                    if not self._hits[ip] or now - self._hits[ip][-1] > RATE_LIMIT_WINDOW_S:
                        self._hits.pop(ip, None)
            return True


def create_server(
    assistant: Any,
    token: str,
    host: str = DEFAULT_HOST,
    port: int = DEFAULT_PORT,
    allowed_origins: frozenset[str] | None = None,
    command_broker: CommandBroker | None = None,
) -> ThreadingHTTPServer:
    """Cria o servidor; separado da inicializacao para facilitar testes automatizados."""
    if len(token) < 40:
        raise ValueError("O token da ponte precisa ter pelo menos 40 caracteres.")
    service = AssistantService(assistant)
    origins = allowed_origins if allowed_origins is not None else _allowed_origins()
    limiter = _RateLimiter()
    broker = command_broker or CommandBroker()

    class Handler(BaseHTTPRequestHandler):
        server_version = "JarvisLocalBridge"
        sys_version = ""

        def log_message(self, format: str, *args: object) -> None:
            # Nao registra corpos, comandos nem cabecalhos de autorizacao.
            logger.info("ponte %s - %s", self.client_address[0], format % args)

        def _send_json(self, status: int, payload: dict[str, Any]) -> None:
            data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(data)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            self._add_cors_headers()
            self.end_headers()
            self.wfile.write(data)

        def _add_cors_headers(self) -> None:
            origin = self.headers.get("Origin", "").rstrip("/")
            if origin and origin in origins:
                self.send_header("Access-Control-Allow-Origin", origin)
                self.send_header("Vary", "Origin")
                self.send_header("Access-Control-Allow-Methods", "GET, POST, OPTIONS")
                self.send_header("Access-Control-Allow-Headers", "Authorization, Content-Type")
                self.send_header("Access-Control-Max-Age", "600")

        def _origin_ok(self) -> bool:
            origin = self.headers.get("Origin")
            return not origin or origin.rstrip("/") in origins

        def _authorized(self) -> bool:
            supplied = self.headers.get("Authorization", "")
            scheme, _, candidate = supplied.partition(" ")
            return scheme.lower() == "bearer" and hmac.compare_digest(candidate, token)

        def do_OPTIONS(self) -> None:  # noqa: N802
            if not self._origin_ok():
                self._send_json(403, {"error": "origem nao autorizada"})
                return
            self.send_response(204)
            self._add_cors_headers()
            self.send_header("Content-Length", "0")
            self.end_headers()

        def do_GET(self) -> None:  # noqa: N802
            path = urlsplit(self.path).path
            if path == "/health":
                self._send_json(200, {"ok": True, "service": "jarvis-bridge"})
                return
            if path not in ("/api/status", "/api/permissions", "/api/commands/next"):
                self._send_json(404, {"error": "rota nao encontrada"})
                return
            if not self._origin_ok():
                self._send_json(403, {"error": "origem nao autorizada"})
            elif not self._authorized():
                self._send_json(401, {"error": "nao autorizado"})
            elif path == "/api/status":
                self._send_json(200, {"pc": "online", "assistant": service.state})
            elif path == "/api/commands/next":
                self._send_json(200, {"command": broker.take()})
            else:
                from jarvis.tools import permissoes
                from jarvis.ui import preferencias

                self._send_json(
                    200,
                    {
                        "permissions": preferencias.carregar_permissoes(),
                        "file_levels": dict(permissoes.ROTULOS_ARQUIVOS),
                        "descriptions": dict(permissoes.DESCRICOES_CHAVES),
                        "always_blocked": list(permissoes.SEMPRE_BLOQUEADO),
                    },
                )

        def do_POST(self) -> None:  # noqa: N802
            path = urlsplit(self.path).path
            if path not in (
                "/api/chat",
                "/api/permissions",
                "/api/commands",
                "/api/commands/result",
            ):
                self._send_json(404, {"error": "rota nao encontrada"})
                return
            if not self._origin_ok():
                self._send_json(403, {"error": "origem nao autorizada"})
                return
            if not self._authorized():
                self._send_json(401, {"error": "nao autorizado"})
                return
            if not limiter.allowed(self.client_address[0]):
                self._send_json(429, {"error": "muitas requisicoes; tente novamente em instantes"})
                return
            try:
                raw_length = self.headers.get("Content-Length", "")
                length = int(raw_length)
                if length < 1 or length > MAX_BODY_BYTES:
                    raise ValueError
                raw = self.rfile.read(length)
                body = json.loads(raw.decode("utf-8"))
            except (ValueError, UnicodeDecodeError, json.JSONDecodeError):
                self._send_json(400, {"error": "corpo JSON invalido ou muito grande"})
                return
            if not isinstance(body, dict):
                self._send_json(400, {"error": "corpo JSON invalido"})
                return
            if path == "/api/commands":
                action = body.get("action")
                if action not in ("on", "off"):
                    self._send_json(400, {"success": False, "error": "action precisa ser on/off"})
                    return
                result = broker.submit(action)
                self._send_json(200 if result.get("success") else 504, result)
                return
            if path == "/api/commands/result":
                command_id = body.get("id")
                success = body.get("success")
                if (
                    not isinstance(command_id, str)
                    or len(command_id) != 32
                    or not isinstance(success, bool)
                ):
                    self._send_json(
                        400, {"success": False, "error": "resultado de comando invalido"}
                    )
                    return
                result = {
                    "success": success,
                    "state": body.get("state") if isinstance(body.get("state"), bool) else None,
                    "error": str(body.get("error", ""))[:300],
                }
                if not broker.complete(command_id, result):
                    self._send_json(
                        404, {"success": False, "error": "comando expirado ou desconhecido"}
                    )
                    return
                self._send_json(200, {"success": True})
                return
            if path == "/api/permissions":
                from jarvis.ui import preferencias

                permissions = body.get("permissions")
                # Clientes Android antigos enviam o contrato de cinco chaves. A nova
                # permissao nunca e ativada implicitamente por um cliente desatualizado.
                if isinstance(permissions, dict) and set(permissions) == {
                    "arquivos",
                    "apps",
                    "internet",
                    "email",
                    "outros_drives",
                }:
                    permissions = {**permissions, "casa_inteligente": False}
                if not preferencias.salvar_permissoes(permissions):
                    self._send_json(
                        400, {"error": "permissoes invalidas; nenhuma alteracao foi salva"}
                    )
                    return
                self._send_json(
                    200,
                    {"success": True, "permissions": preferencias.carregar_permissoes()},
                )
                return
            if not isinstance(body.get("message"), str):
                self._send_json(400, {"error": "informe message como texto"})
                return
            message = body["message"].strip()
            if not message or len(message) > MAX_MESSAGE_CHARS:
                self._send_json(
                    400,
                    {"error": f"message deve ter de 1 a {MAX_MESSAGE_CHARS} caracteres"},
                )
                return
            reply = service.ask(message)
            if reply is None:
                self._send_json(409, {"error": "o JARVIS ja esta processando outro pedido"})
                return
            self._send_json(200, {"reply": reply, "pc": "online", "assistant": "ready"})

    class Server(ThreadingHTTPServer):
        daemon_threads = True
        allow_reuse_address = True

    return Server((host, port), Handler)


def run_bridge(settings: Any) -> None:
    """Inicializa Gemini + ToolRegistry e mantem a ponte local ativa."""
    from jarvis.assistants.text_assistant import TextAssistant
    from jarvis.tools import ToolRegistry

    token_path = pasta_usuario() / TOKEN_FILE
    token, created = _read_or_create_token(token_path)
    host = os.getenv("JARVIS_BRIDGE_HOST", DEFAULT_HOST)
    port_raw = os.getenv("JARVIS_BRIDGE_PORT", str(DEFAULT_PORT))
    try:
        port = int(port_raw)
    except ValueError as exc:
        raise RuntimeError("JARVIS_BRIDGE_PORT precisa ser um numero.") from exc
    if not 1024 <= port <= 65535:
        raise RuntimeError("A porta da ponte precisa estar entre 1024 e 65535.")

    registry = ToolRegistry(settings)
    assistant = TextAssistant(settings, registry)
    broker = CommandBroker()
    server = create_server(assistant, token, host, port, command_broker=broker)

    print("JARVIS: ponte local iniciada.")
    print(f"Porta: {port} | arquivo do token: {token_path}")
    if created:
        print("TOKEN NOVO (copie para a configuracao local do Android; nao envie em chats):")
        print(token)
    print("Enderecos para testar:")
    for address in _lan_ipv4_addresses():
        print(f"  http://{address}:{port}/health")
    print("Use somente em rede Wi-Fi privada. Nao crie redirecionamento de porta no roteador.")
    print("Pressione Ctrl+C para encerrar.")
    try:
        server.serve_forever(poll_interval=0.5)
    except KeyboardInterrupt:
        print("\nJARVIS: ponte encerrada.")
    finally:
        server.server_close()
