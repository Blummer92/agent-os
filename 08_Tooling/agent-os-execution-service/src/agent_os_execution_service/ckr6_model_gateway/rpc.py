"""Gateway-side worker RPC. A frame never carries an admission decision.

The opt-in one-shot pilot also takes its prompt entirely from the host binding.

The task binding (repository, issue, task, attempt, hints) is fixed by the
trusted supervisor when the connection is created, so a worker cannot change
the identity or materiality inputs it is admitted under. Frames with any field
outside the per-method allow-list are refused.
"""
from __future__ import annotations

import json
import secrets
import socket
import threading
from typing import Any

from .contract import InvocationRequest, StopBoundary
from .gateway import ModelGateway

MAX_FRAME_BYTES = 1024 * 1024
_ALLOWED = {
    "open": frozenset({"method"}),
    "invoke": frozenset({"method"}),
    "turn": frozenset({"method", "session", "kind", "prompt", "key"}),
    "stream": frozenset({"method", "session", "prompt", "key"}),
    "child": frozenset({"method", "session"}),
    "close": frozenset({"method", "session"}),
}


class GatewayRpcServer:
    def __init__(
        self, gateway: ModelGateway, binding: InvocationRequest, *,
        max_opens: int = 2, one_shot_pilot: bool = False,
    ) -> None:
        if type(one_shot_pilot) is not bool:
            raise TypeError("one-shot-pilot-requires-boolean")
        if one_shot_pilot:
            if not gateway.guidance_pilot_configured:
                raise ValueError("one-shot-pilot-requires-guidance")
            if type(binding) is not InvocationRequest:
                raise ValueError("one-shot-pilot-requires-trusted-binding")
            binding.validate()
            if binding.operation != "issue-start" or binding.kind != "normal" or not binding.prompt.strip():
                raise ValueError("one-shot-pilot-requires-bound-issue-start")
        self._one_shot_pilot = one_shot_pilot
        self._gateway = gateway
        self._binding = binding
        self._max_opens = max_opens
        self._entries = 0
        self._entry_lock = threading.Lock()
        self.cancel = threading.Event()  # set by the TRUSTED side to cancel in-flight admission

    @staticmethod
    def _bad(reason: str = "bad-frame") -> dict[str, Any]:
        return {"admitted": False, "reason": reason}

    def serve(self, sock: socket.socket) -> None:
        owned: set[str] = set()
        reader = sock.makefile("rb")
        writer = sock.makefile("wb")

        def send(frame: dict[str, Any]) -> None:
            writer.write(json.dumps(frame).encode() + b"\n")
            writer.flush()

        conn_id = secrets.token_hex(8)  # unique per connection: two workers can never share an admission id
        try:
            while True:
                line = reader.readline(MAX_FRAME_BYTES + 1)
                if not line:
                    return
                if len(line) > MAX_FRAME_BYTES and not line.endswith(b"\n"):
                    while not line.endswith(b"\n"):  # discard the rest of the oversized frame: no desync
                        line = reader.readline(MAX_FRAME_BYTES)
                        if not line:
                            return
                    send(self._bad())
                    continue
                try:
                    frame = json.loads(line)
                    method = frame["method"]
                    if (type(frame) is not dict or method not in _ALLOWED
                            or set(frame) - _ALLOWED[method]):
                        raise ValueError
                except Exception:  # noqa: BLE001 - incl. RecursionError on hostile nesting: refuse, never die
                    send(self._bad())
                    continue
                try:
                    self._handle(frame, method, owned, send, conn_id)
                except (OSError, ValueError):
                    raise
                except Exception:  # noqa: BLE001 - fail closed on anything unexpected from one frame
                    send(self._bad("internal-error"))
        except (OSError, ValueError):
            return
        finally:
            for token in owned:
                self._gateway.session_close(token)

    def _owned(self, frame: dict[str, Any], owned: set[str]) -> str | None:
        token = frame.get("session")
        return token if isinstance(token, str) and token in owned else None

    def _reserve_entry(self, limit: int) -> int | None:
        with self._entry_lock:
            if self._entries >= limit:
                return None
            self._entries += 1
            return self._entries

    def _handle(self, frame: dict[str, Any], method: str, owned: set[str], send, conn_id: str) -> None:
        gw = self._gateway
        if method == "invoke":
            if not self._one_shot_pilot:
                send(self._bad("one-shot-pilot-not-enabled"))
                return
            # Spend the trusted launch's budget even if admission is refused.
            if self._reserve_entry(1) is None:
                send(self._bad("one-shot-pilot-already-used"))
                return
            bound = self._binding.with_(invocation_id=f"{self._binding.invocation_id}:{conn_id}:invoke")
            out = gw.invoke(bound, cancel=self.cancel, require_guidance=True)
            send({"admitted": out.admitted, "reason": out.reason, "output": out.output})
            return
        if self._one_shot_pilot:
            send(self._bad("one-shot-pilot-only"))
            return
        if method == "open":
            entry = self._reserve_entry(self._max_opens)
            if entry is None:
                send(self._bad("open-limit-reached")); return
            outcome = gw.open_session(self._binding.with_(invocation_id=f"{self._binding.invocation_id}:{conn_id}:open:{entry}"),
                                      cancel=self.cancel)
            if outcome.session:
                owned.add(outcome.session)
            send({"admitted": outcome.admitted, "reason": outcome.reason, "session": outcome.session})
            return
        token = self._owned(frame, owned)
        if token is None:
            send(self._bad("unknown-session")); return
        if method == "turn":
            if type(frame.get("prompt")) is not str or type(frame.get("key")) is not str or type(frame.get("kind")) is not str:
                send(self._bad()); return
            out = gw.session_turn(token, frame["kind"], frame["prompt"], idempotency_key=frame["key"], cancel=self.cancel)
            send({"admitted": out.admitted, "reason": out.reason, "output": out.output})
        elif method == "stream":
            if type(frame.get("prompt")) is not str or type(frame.get("key")) is not str:
                send(self._bad()); return
            try:
                for chunk in gw.session_stream(token, frame["prompt"], idempotency_key=frame["key"], cancel=self.cancel):
                    send({"admitted": True, "chunk": chunk})
                send({"admitted": True, "done": True})
            except StopBoundary as exc:
                send(self._bad(exc.reason))
        elif method == "child":
            out = gw.session_child(token)
            if out.session:
                owned.add(out.session)
            send({"admitted": out.admitted, "reason": out.reason, "session": out.session})
        elif method == "close":
            gw.session_close(token)
            owned.discard(token)
            send({"admitted": False, "reason": "closed"})
