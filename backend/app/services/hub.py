import asyncio
import contextlib
import json
import logging
import uuid
from dataclasses import dataclass
from typing import Any

from fastapi import WebSocket
from redis.asyncio import Redis
from redis.exceptions import RedisError

SEND_TIMEOUT_S = 5.0
CHANNEL_PREFIX = "mk:hub:"
RECONNECT_DELAY_S = 1.0

log = logging.getLogger(__name__)


@dataclass(eq=False)
class Connection:
    ws: WebSocket
    privileged: bool  # Mitglied/Admin: sieht auch Moderationsereignisse


class Hub:
    """Verteilt Live-Ereignisse an die WebSockets eines Projekts, über alle Worker-Prozesse.

    Die Verbindungen selbst bleiben im Prozess, der sie angenommen hat. Ereignisse gehen über
    Redis Pub/Sub (ein Kanal pro Projekt); jeder Worker hört alle Kanäle mit und stellt an seine
    eigenen Verbindungen zu. Auch ein Ereignis aus demselben Prozess nimmt diesen Weg, damit die
    Reihenfolge für alle Clients gleich ist.
    """

    def __init__(self, redis: Redis) -> None:
        self._redis = redis
        self._rooms: dict[uuid.UUID, set[Connection]] = {}
        self._task: asyncio.Task[None] | None = None

    # ------------------------------------------------------------ Lebenszyklus

    async def start(self) -> None:
        """Abonniert die Projektkanäle; kehrt erst zurück, wenn Redis das bestätigt hat."""
        ready = asyncio.get_running_loop().create_future()
        self._task = asyncio.create_task(self._listen(ready))
        await ready

    async def stop(self) -> None:
        if self._task is not None:
            self._task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await self._task
            self._task = None

    async def _listen(self, ready: asyncio.Future[None]) -> None:
        while True:
            pubsub = self._redis.pubsub(ignore_subscribe_messages=False)
            try:
                await pubsub.psubscribe(CHANNEL_PREFIX + "*")
                async for message in pubsub.listen():
                    if message["type"] == "psubscribe":
                        if not ready.done():
                            ready.set_result(None)
                    elif message["type"] == "pmessage":
                        await self._dispatch(message["channel"], message["data"])
            except (RedisError, OSError) as exc:
                if not ready.done():
                    ready.set_exception(exc)
                    return
                log.warning("Redis-Verbindung des Hubs unterbrochen, neuer Versuch: %s", exc)
                await asyncio.sleep(RECONNECT_DELAY_S)
            finally:
                with contextlib.suppress(Exception):
                    await pubsub.aclose()

    async def _dispatch(self, channel: bytes, data: bytes) -> None:
        try:
            project_id = uuid.UUID(channel.decode().removeprefix(CHANNEL_PREFIX))
            event = json.loads(data)
            match event["op"]:
                case "publish":
                    await self._send_local(project_id, event["public"], event["privileged"])
                case "close_unprivileged":
                    await self._close_local(project_id, only_unprivileged=True)
                case "close_all":
                    await self._close_local(project_id, only_unprivileged=False)
        except Exception:  # ein kaputtes Ereignis darf den Empfang nicht beenden
            log.exception("Hub-Ereignis konnte nicht verteilt werden")

    # ------------------------------------------------------------ Verbindungen dieses Prozesses

    def add(self, project_id: uuid.UUID, ws: WebSocket, privileged: bool) -> Connection:
        conn = Connection(ws, privileged)
        self._rooms.setdefault(project_id, set()).add(conn)
        return conn

    def remove(self, project_id: uuid.UUID, conn: Connection) -> None:
        room = self._rooms.get(project_id)
        if room is None:
            return
        room.discard(conn)
        if not room:
            self._rooms.pop(project_id, None)

    async def _send_local(
        self,
        project_id: uuid.UUID,
        public: dict[str, Any] | None,
        privileged: dict[str, Any] | None,
    ) -> None:
        for conn in list(self._rooms.get(project_id, ())):
            message = privileged if (conn.privileged and privileged is not None) else public
            if message is None:
                continue
            try:
                await asyncio.wait_for(conn.ws.send_json(message), SEND_TIMEOUT_S)
            except Exception:  # kaputte Verbindung einfach entfernen
                self.remove(project_id, conn)

    async def _close_local(self, project_id: uuid.UUID, only_unprivileged: bool) -> None:
        for conn in list(self._rooms.get(project_id, ())):
            if only_unprivileged and conn.privileged:
                continue
            self.remove(project_id, conn)
            with contextlib.suppress(Exception):
                await conn.ws.close(code=1008)

    # ------------------------------------------------------------ Ereignisse an alle Worker

    async def _broadcast(self, project_id: uuid.UUID, event: dict[str, Any]) -> None:
        await self._redis.publish(f"{CHANNEL_PREFIX}{project_id}", json.dumps(event))

    async def publish(
        self,
        project_id: uuid.UUID,
        public: dict[str, Any] | None,
        privileged: dict[str, Any] | None = None,
    ) -> None:
        """Sendet `public` an alle; `privileged` (falls gesetzt) ersetzt es für Mitglieder/Admin."""
        await self._broadcast(
            project_id, {"op": "publish", "public": public, "privileged": privileged}
        )

    async def close_unprivileged(self, project_id: uuid.UUID) -> None:
        await self._broadcast(project_id, {"op": "close_unprivileged"})

    async def close_all(self, project_id: uuid.UUID) -> None:
        await self._broadcast(project_id, {"op": "close_all"})
