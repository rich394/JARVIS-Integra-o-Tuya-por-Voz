"""Fila autenticada de comandos entre o JARVIS do Windows e o gateway Android."""

from __future__ import annotations

import queue
import threading
import time
import uuid
from typing import Any


class CommandBroker:
    """Entrega somente comandos de luz permitidos e aguarda o resultado do Android."""

    def __init__(self, timeout_s: float = 45.0, max_pending: int = 16) -> None:
        self.timeout_s = timeout_s
        self._queue: queue.Queue[dict[str, str]] = queue.Queue(maxsize=max_pending)
        self._lock = threading.Lock()
        self._pending: dict[str, dict[str, Any]] = {}

    def submit(self, action: str) -> dict[str, Any]:
        if action not in ("on", "off"):
            return {"success": False, "error": "Ação de luz inválida."}
        command_id = uuid.uuid4().hex
        event = threading.Event()
        item = {"id": command_id, "action": action, "created": time.monotonic()}
        with self._lock:
            self._pending[command_id] = {"event": event, "result": None}
            try:
                self._queue.put_nowait({"id": command_id, "action": action})
            except queue.Full:
                self._pending.pop(command_id, None)
                return {"success": False, "error": "A fila da casa inteligente está ocupada."}
        if not event.wait(self.timeout_s):
            with self._lock:
                self._pending.pop(command_id, None)
            return {"success": False, "error": "O celular não respondeu a tempo. Confira o Termux e tente novamente."}
        with self._lock:
            pending = self._pending.pop(command_id, None)
        return pending["result"] if pending and pending["result"] else {
            "success": False, "error": "O resultado do comando não foi recebido."
        }

    def take(self) -> dict[str, str] | None:
        while True:
            try:
                command = self._queue.get_nowait()
            except queue.Empty:
                return None
            with self._lock:
                if command["id"] in self._pending:
                    return command

    def complete(self, command_id: str, result: dict[str, Any]) -> bool:
        with self._lock:
            pending = self._pending.get(command_id)
            if pending is None:
                return False
            pending["result"] = result
            pending["event"].set()
            return True
