from __future__ import annotations

import json
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any
from urllib.parse import parse_qs, urlparse

from .service import BenchService
from .versioning import BENCHD_API_VERSION, BENCHD_CLIENT_COMPAT


class BenchdHttpServer(ThreadingHTTPServer):
    def __init__(self, server_address: tuple[str, int], service: BenchService):
        super().__init__(server_address, BenchdRequestHandler)
        self.service = service


class BenchdRequestHandler(BaseHTTPRequestHandler):
    server: BenchdHttpServer

    def log_message(self, format: str, *args: object) -> None:  # noqa: A003
        return

    def _read_json_body(self) -> dict[str, Any]:
        content_length = int(self.headers.get("Content-Length", "0") or "0")
        if content_length <= 0:
            return {}
        raw = self.rfile.read(content_length)
        if not raw:
            return {}
        return json.loads(raw.decode("utf-8"))

    def _write_json(self, status: HTTPStatus, payload: dict[str, Any]) -> None:
        encoded = (json.dumps(payload, sort_keys=True) + "\n").encode("utf-8")
        self.send_response(int(status))
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(encoded)))
        self.end_headers()
        self.wfile.write(encoded)

    def _write_error(self, status: HTTPStatus, code: str, message: str) -> None:
        self._write_json(status, {"error": {"code": code, "message": message}})

    def _parsed_url(self):
        return urlparse(self.path)

    def _path_parts(self) -> list[str]:
        path = self._parsed_url().path
        return [part for part in path.split("/") if part]

    def _query_bool(self, key: str, *, default: bool = False) -> bool:
        parsed = self._parsed_url()
        values = parse_qs(parsed.query).get(key, [])
        if not values:
            return default
        value = str(values[-1]).strip().lower()
        return value in {"1", "true", "yes", "y", "on"}

    def do_GET(self) -> None:  # noqa: N802
        try:
            parts = self._path_parts()
            if parts == ["health"]:
                instruments = self.server.service.get_instruments(refresh=False)
                capabilities = instruments.get("capabilities", {}) if isinstance(instruments, dict) else {}
                readiness = {
                    "uut.reset": bool(capabilities.get("uut.reset")),
                    "power.source_set": bool(capabilities.get("power.source_set")),
                    "capture.saleae.start": bool(capabilities.get("capture.saleae.start")),
                    "capture.ppk2.start": bool(capabilities.get("capture.ppk2.start")),
                }
                self._write_json(
                    HTTPStatus.OK,
                    {
                        "ok": True,
                        "api_version": BENCHD_API_VERSION,
                        "client_compat": BENCHD_CLIENT_COMPAT,
                        "readiness": readiness,
                    },
                )
                return
            if parts == ["v1", "instruments"]:
                self._write_json(HTTPStatus.OK, self.server.service.get_instruments(refresh=False))
                return
            if parts == ["v1", "capabilities"]:
                refresh = self._query_bool("refresh", default=False)
                self._write_json(HTTPStatus.OK, self.server.service.get_capabilities(refresh=refresh))
                return
            if parts == ["v1", "endpoints"]:
                self._write_json(HTTPStatus.OK, self.server.service.get_endpoints())
                return

            self._write_error(HTTPStatus.NOT_FOUND, "not_found", f"unknown route: {self.path}")
        except KeyError as exc:
            self._write_error(HTTPStatus.NOT_FOUND, "not_found", str(exc))
        except ValueError as exc:
            self._write_error(HTTPStatus.BAD_REQUEST, "invalid_request", str(exc))
        except Exception as exc:
            self._write_error(HTTPStatus.INTERNAL_SERVER_ERROR, "internal_error", str(exc))

    def do_POST(self) -> None:  # noqa: N802
        try:
            parts = self._path_parts()
            body = self._read_json_body()

            if parts == ["v1", "instruments", "refresh"]:
                self._write_json(HTTPStatus.OK, self.server.service.refresh_instruments())
                return
            if parts == ["v1", "disconnect"]:
                targets = body.get("targets")
                if targets is None:
                    parsed_targets = None
                elif isinstance(targets, list):
                    parsed_targets = [str(item) for item in targets]
                else:
                    raise ValueError("targets must be a list of strings")
                self._write_json(
                    HTTPStatus.OK,
                    self.server.service.disconnect(targets=parsed_targets, force=bool(body.get("force", False))),
                )
                return
            if len(parts) == 3 and parts[:2] == ["v1", "actions"]:
                action = parts[2]
                self._write_json(HTTPStatus.OK, self.server.service.invoke_action(action, body))
                return

            self._write_error(HTTPStatus.NOT_FOUND, "not_found", f"unknown route: {self.path}")
        except KeyError as exc:
            self._write_error(HTTPStatus.NOT_FOUND, "not_found", str(exc))
        except ValueError as exc:
            self._write_error(HTTPStatus.BAD_REQUEST, "invalid_request", str(exc))
        except RuntimeError as exc:
            self._write_error(HTTPStatus.CONFLICT, "runtime_error", str(exc))
        except Exception as exc:
            self._write_error(HTTPStatus.INTERNAL_SERVER_ERROR, "internal_error", str(exc))
