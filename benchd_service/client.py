from __future__ import annotations

import json
from typing import Any
from urllib import error, parse, request


class BenchdHttpClient:
    def __init__(
        self,
        base_url: str = "http://127.0.0.1:8787",
        *,
        enforce_compat: bool = True,
        client_version: str = "0.2.0",
        expected_api_major: str = "2",
    ) -> None:
        self.base_url = base_url.rstrip("/")
        self._enforce_compat = bool(enforce_compat)
        self._client_version = str(client_version).strip() or "0.1.0"
        self._expected_api_major = str(expected_api_major).strip() or "1"
        self._compat_checked = False

    def _url(self, path: str) -> str:
        return f"{self.base_url}{path}"

    def _request_json(self, method: str, path: str, payload: dict[str, Any] | None = None) -> dict[str, Any]:
        data = None
        headers = {"Accept": "application/json"}
        if payload is not None:
            data = json.dumps(payload).encode("utf-8")
            headers["Content-Type"] = "application/json"

        req = request.Request(self._url(path), data=data, method=method.upper(), headers=headers)
        try:
            with request.urlopen(req, timeout=30.0) as resp:
                raw = resp.read().decode("utf-8")
        except error.HTTPError as exc:
            raw = exc.read().decode("utf-8") if exc.fp is not None else ""
            message = f"HTTP {exc.code}"
            if raw:
                try:
                    err = json.loads(raw)
                    message = str(err.get("error", {}).get("message") or message)
                except Exception:
                    pass
            raise RuntimeError(message) from exc

        if not raw.strip():
            return {}
        payload_obj = json.loads(raw)
        if not isinstance(payload_obj, dict):
            raise RuntimeError(f"unexpected JSON payload type: {type(payload_obj)!r}")
        return payload_obj

    def health(self) -> dict[str, Any]:
        return self._request_json("GET", "/health")

    def _ensure_compat(self) -> None:
        if not self._enforce_compat or self._compat_checked:
            return
        payload = self.health()
        api_version = str(payload.get("api_version", "")).strip()
        if not api_version:
            raise RuntimeError("benchd health payload missing api_version")
        actual_major = api_version.split(".", 1)[0]
        if actual_major != self._expected_api_major:
            raise RuntimeError(
                f"incompatible benchd API major version for client {self._client_version}: "
                f"expected {self._expected_api_major}.x, got {api_version}"
            )
        self._compat_checked = True

    def detect(self, *, refresh: bool = False) -> dict[str, Any]:
        self._ensure_compat()
        if refresh:
            return self._request_json("POST", "/v1/instruments/refresh", payload={})
        return self._request_json("GET", "/v1/instruments")

    def capabilities(self, *, refresh: bool = False) -> dict[str, Any]:
        self._ensure_compat()
        suffix = "?refresh=true" if refresh else ""
        return self._request_json("GET", f"/v1/capabilities{suffix}")

    def endpoints(self) -> dict[str, Any]:
        self._ensure_compat()
        return self._request_json("GET", "/v1/endpoints")

    def disconnect(self, *, targets: list[str] | None = None, force: bool = False) -> dict[str, Any]:
        self._ensure_compat()
        payload: dict[str, Any] = {"force": bool(force)}
        if targets is not None:
            payload["targets"] = [str(item) for item in targets]
        return self._request_json("POST", "/v1/disconnect", payload=payload)

    def invoke_action(self, action: str, payload: dict[str, Any] | None = None) -> dict[str, Any]:
        self._ensure_compat()
        quoted = parse.quote(action, safe="")
        return self._request_json("POST", f"/v1/actions/{quoted}", payload=payload or {})
