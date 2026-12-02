"""Schlanker HTTP-Client für die REST-API der Messdaten Karte (Bearer-Token)."""

import os
from dataclasses import dataclass
from typing import Any

import httpx

DEFAULT_TIMEOUT_S = 60.0

# Hinweise für das Modell zu Fehlercodes, die auf die Konfiguration des Tokens zurückgehen
HINTS = {
    "invalid_token": "The configured API token is unknown, revoked or expired.",
    "insufficient_scope": "The configured API token needs the scope `full`.",
    "token_project_restricted": (
        "The configured API token is bound to one project; account-wide actions such as "
        "listing or creating projects need an unbound token."
    ),
    "token_project_mismatch": "The configured API token is bound to a different project.",
    "project_archived": "The project is archived; unarchive it first to change data.",
}


class ConfigError(RuntimeError):
    pass


class ApiCallError(Exception):
    """Fehlerantwort der API mit maschinenlesbarem `code`."""

    def __init__(self, status: int, code: str, message: str, details: list[dict] | None = None):
        super().__init__(f"{status} {code}: {message}")
        self.status = status
        self.code = code
        self.message = message
        self.details = details or []

    def describe(self) -> str:
        def field(d: dict) -> str:
            return f" (field `{d['field']}`)" if d.get("field") else ""

        # Ein Detail, das nur den Fehler selbst wiederholt, liefert bloß das Feld nach
        same = [
            d
            for d in self.details
            if (d.get("code"), d.get("message")) == (self.code, self.message)
        ]
        head = field(same[0]) if len(same) == 1 else ""
        kind = f"API error {self.status}" if self.status else "Connection error"
        lines = [f"{kind} `{self.code}`{head}: {self.message}"]
        for d in self.details:
            if not (head and d is same[0]):
                lines.append(f"- `{d.get('code', '?')}`{field(d)}: {d.get('message', '')}")
        if hint := HINTS.get(self.code):
            lines.append(hint)
        return "\n".join(lines)


@dataclass(frozen=True)
class Config:
    base_url: str
    token: str
    timeout_s: float = DEFAULT_TIMEOUT_S

    @classmethod
    def from_env(cls, env: dict[str, str] | None = None) -> Config:
        env = dict(os.environ if env is None else env)
        url = env.get("MESSDATEN_URL", "").strip()
        token = env.get("MESSDATEN_TOKEN", "").strip()
        if not url:
            raise ConfigError("MESSDATEN_URL is not set (e.g. https://karte.example.org)")
        if not token:
            raise ConfigError("MESSDATEN_TOKEN is not set (API token with scope `full`)")
        try:
            timeout = float(env.get("MESSDATEN_TIMEOUT", DEFAULT_TIMEOUT_S))
        except ValueError:
            raise ConfigError("MESSDATEN_TIMEOUT must be a number of seconds") from None
        return cls(base_url=url, token=token, timeout_s=timeout)

    @property
    def api_url(self) -> str:
        """Basis-URL der API; `/api` wird ergänzt, falls es fehlt."""
        url = self.base_url.rstrip("/")
        return url if url.endswith("/api") else f"{url}/api"


class ApiClient:
    def __init__(self, config: Config, transport: httpx.AsyncBaseTransport | None = None):
        self.config = config
        self._http = httpx.AsyncClient(
            base_url=config.api_url,
            headers={
                "Authorization": f"Bearer {config.token}",
                "User-Agent": "messdaten-karte-mcp/0.1",
            },
            timeout=config.timeout_s,
            transport=transport,
        )

    async def aclose(self) -> None:
        await self._http.aclose()

    async def request(
        self,
        method: str,
        path: str,
        *,
        params: dict[str, Any] | None = None,
        json: Any = None,
    ) -> httpx.Response:
        clean = {k: v for k, v in (params or {}).items() if v is not None}
        try:
            response = await self._http.request(method, path, params=clean, json=json)
        except httpx.HTTPError as exc:
            raise ApiCallError(
                0, "connection_failed", f"Cannot reach {self.config.api_url}: {exc}"
            ) from exc
        if response.is_error:
            raise _error_from(response)
        return response

    async def get(self, path: str, **params: Any) -> Any:
        return (await self.request("GET", path, params=params)).json()

    async def send(self, method: str, path: str, body: Any = None) -> Any:
        response = await self.request(method, path, json=body)
        return response.json() if response.content else None


def _error_from(response: httpx.Response) -> ApiCallError:
    try:
        body = response.json()
    except ValueError:
        body = None
    if isinstance(body, dict) and "code" in body:
        return ApiCallError(
            response.status_code,
            str(body["code"]),
            str(body.get("message", "")),
            body.get("details"),
        )
    text = response.text.strip()[:200] or response.reason_phrase
    return ApiCallError(response.status_code, "http_error", text)
