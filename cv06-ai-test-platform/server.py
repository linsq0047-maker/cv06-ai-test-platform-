from __future__ import annotations

import json
import mimetypes
import os
import re
import secrets
import sys
import urllib.error
import urllib.request
import webbrowser
from datetime import datetime
from http.server import ThreadingHTTPServer, BaseHTTPRequestHandler
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlparse

from core import MockEnvironment, extract_output_text, read_json, tool_calls, write_json


ROOT = Path(__file__).resolve().parent
WEB = ROOT / "web"
BASELINE = ROOT / "data" / "baseline"
CURRENT = ROOT / "data" / "current"
SNAPSHOTS = ROOT / "data" / "snapshots"
SESSIONS = ROOT / "data" / "sessions"
SETTINGS_PATH = ROOT / "config" / "settings.json"


def json_bytes(value: Any) -> bytes:
    return json.dumps(value, ensure_ascii=False).encode("utf-8")


def safe_name(value: str) -> str:
    value = re.sub(r"[^0-9A-Za-z._-]+", "-", value.strip())
    return value.strip("-.") or "snapshot"


def resource_path(kind: str, unit: str = "F", baseline: bool = False) -> Path:
    root = BASELINE if baseline else CURRENT
    mapping = {
        "prompt": root / f"prompt-{unit.upper()}.md",
        "table": root / "cooking-ingredients-CV06.json",
        "tools": root / "tools",
    }
    if kind not in mapping:
        raise ValueError("Unknown resource kind")
    return mapping[kind]


def load_tools(unit: str, baseline: bool = False) -> list[dict[str, Any]]:
    tools_dir = resource_path("tools", unit, baseline)
    index = read_json(tools_dir / "index.json")
    return [read_json(tools_dir / filename) for filename in index[unit.upper()]]


def api_request(api_base: str, api_key: str, payload: dict[str, Any]) -> dict[str, Any]:
    request = urllib.request.Request(
        api_base.rstrip("/") + "/responses",
        data=json_bytes(payload),
        headers={"Authorization": f"Bearer {api_key}", "Content-Type": "application/json"},
        method="POST",
    )
    try:
        with urllib.request.urlopen(request, timeout=180) as response:
            return json.loads(response.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        body = exc.read().decode("utf-8", errors="replace")
        try:
            detail = json.loads(body)
        except json.JSONDecodeError:
            detail = body
        raise RuntimeError(f"OpenAI API HTTP {exc.code}: {detail}") from exc
    except urllib.error.URLError as exc:
        raise RuntimeError(f"OpenAI API connection failed: {exc.reason}") from exc


class Handler(BaseHTTPRequestHandler):
    server_version = "CV06TestPlatform/1.0"

    def log_message(self, fmt: str, *args: Any) -> None:
        sys.stdout.write("[%s] %s\n" % (self.log_date_time_string(), fmt % args))

    def send_json(self, status: int, value: Any) -> None:
        body = json_bytes(value)
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def read_body(self) -> dict[str, Any]:
        length = int(self.headers.get("Content-Length", "0"))
        return json.loads(self.rfile.read(length).decode("utf-8")) if length else {}

    def do_GET(self) -> None:
        parsed = urlparse(self.path)
        try:
            if parsed.path == "/api/config":
                settings = read_json(SETTINGS_PATH)
                self.send_json(200, {"settings": settings, "hasEnvironmentApiKey": bool(os.getenv("OPENAI_API_KEY"))})
                return
            if parsed.path == "/api/resource":
                query = parse_qs(parsed.query)
                kind = query.get("kind", ["prompt"])[0]
                unit = query.get("unit", ["F"])[0].upper()
                baseline = query.get("baseline", ["false"])[0].lower() == "true"
                path = resource_path(kind, unit, baseline)
                value = load_tools(unit, baseline) if kind == "tools" else (
                    read_json(path) if path.suffix == ".json" else path.read_text(encoding="utf-8")
                )
                self.send_json(200, {"kind": kind, "unit": unit, "baseline": baseline, "value": value})
                return
            if parsed.path == "/api/snapshots":
                snapshots = []
                for path in sorted(SNAPSHOTS.glob("*.json"), reverse=True):
                    data = read_json(path)
                    snapshots.append({"id": path.stem, "name": data.get("name"), "createdAt": data.get("createdAt")})
                self.send_json(200, snapshots)
                return
            if parsed.path.startswith("/api/snapshots/"):
                snapshot_id = safe_name(parsed.path.rsplit("/", 1)[-1])
                self.send_json(200, read_json(SNAPSHOTS / f"{snapshot_id}.json"))
                return
            self.serve_static(parsed.path)
        except Exception as exc:
            self.send_json(400, {"error": str(exc)})

    def do_PUT(self) -> None:
        parsed = urlparse(self.path)
        try:
            if parsed.path != "/api/resource":
                self.send_json(404, {"error": "Not found"})
                return
            query = parse_qs(parsed.query)
            kind = query.get("kind", ["prompt"])[0]
            unit = query.get("unit", ["F"])[0].upper()
            body = self.read_body()
            value = body.get("value")
            path = resource_path(kind, unit, False)
            if kind == "prompt":
                path.write_text(str(value), encoding="utf-8")
            elif kind == "table":
                if not isinstance(value, list):
                    raise ValueError("Cooking table must be a JSON array")
                write_json(path, value)
            elif kind == "tools":
                if not isinstance(value, list):
                    raise ValueError("Tools must be a JSON array")
                tools_dir = path
                index = read_json(tools_dir / "index.json")
                current_files = index[unit]
                if len(current_files) != len(value):
                    raise ValueError("Tool count must match the current index")
                for filename, tool in zip(current_files, value):
                    write_json(tools_dir / filename, tool)
            else:
                raise ValueError("Unknown resource kind")
            self.send_json(200, {"saved": True})
        except Exception as exc:
            self.send_json(400, {"error": str(exc)})

    def do_POST(self) -> None:
        parsed = urlparse(self.path)
        try:
            body = self.read_body()
            if parsed.path == "/api/chat":
                self.send_json(200, self.run_chat(body))
                return
            if parsed.path == "/api/snapshots":
                name = str(body.get("name") or datetime.now().strftime("snapshot-%Y%m%d-%H%M%S"))
                snapshot_id = datetime.now().strftime("%Y%m%d-%H%M%S-") + safe_name(name)
                snapshot = {
                    "name": name,
                    "createdAt": datetime.now().astimezone().isoformat(),
                    "prompts": {
                        "C": resource_path("prompt", "C").read_text(encoding="utf-8"),
                        "F": resource_path("prompt", "F").read_text(encoding="utf-8"),
                    },
                    "table": read_json(resource_path("table")),
                    "tools": {"C": load_tools("C"), "F": load_tools("F")},
                }
                write_json(SNAPSHOTS / f"{snapshot_id}.json", snapshot)
                self.send_json(200, {"id": snapshot_id, "snapshot": snapshot})
                return
            if parsed.path == "/api/restore-baseline":
                for unit in ("C", "F"):
                    resource_path("prompt", unit).write_text(resource_path("prompt", unit, True).read_text(encoding="utf-8"), encoding="utf-8")
                write_json(resource_path("table"), read_json(resource_path("table", baseline=True)))
                for unit in ("C", "F"):
                    tools = load_tools(unit, True)
                    files = read_json(resource_path("tools") / "index.json")[unit]
                    for filename, tool in zip(files, tools):
                        write_json(resource_path("tools") / filename, tool)
                self.send_json(200, {"restored": True})
                return
            self.send_json(404, {"error": "Not found"})
        except Exception as exc:
            self.send_json(400, {"error": str(exc)})

    def run_chat(self, body: dict[str, Any]) -> dict[str, Any]:
        settings = read_json(SETTINGS_PATH)
        api_key = str(body.get("apiKey") or os.getenv("OPENAI_API_KEY") or "").strip()
        if not api_key:
            raise ValueError("Please enter an OpenAI API key or set OPENAI_API_KEY before testing.")
        unit = str(body.get("temperatureUnit") or settings["temperatureUnit"]).upper()
        model = str(body.get("model") or settings["model"])
        api_base = str(body.get("apiBase") or settings["apiBase"])
        use_baseline = bool(body.get("baseline", False))
        instructions = resource_path("prompt", unit, use_baseline).read_text(encoding="utf-8")
        tools = load_tools(unit, use_baseline)
        table = read_json(resource_path("table", baseline=use_baseline))
        input_items = body.get("input") or []
        if not isinstance(input_items, list):
            raise ValueError("input must be an array")
        environment = MockEnvironment.from_payload(body.get("mockState"))
        max_rounds = int(body.get("maxToolRounds") or settings["maxToolRounds"])
        auto_execute = body.get("autoExecuteTools", True)
        request_log: list[dict[str, Any]] = []
        call_log: list[dict[str, Any]] = []
        final_response: dict[str, Any] | None = None

        for round_index in range(max_rounds + 1):
            payload = {
                "model": model,
                "instructions": instructions,
                "input": input_items,
                "tools": tools,
                "tool_choice": body.get("toolChoice", settings["toolChoice"]),
                "parallel_tool_calls": bool(body.get("parallelToolCalls", settings["parallelToolCalls"])),
            }
            request_log.append({"round": round_index + 1, "payload": payload})
            response = api_request(api_base, api_key, payload)
            final_response = response
            output = response.get("output", [])
            input_items.extend(output)
            calls = tool_calls(output)
            if not calls or not auto_execute:
                break
            for call in calls:
                try:
                    arguments = json.loads(call.get("arguments") or "{}")
                except json.JSONDecodeError:
                    arguments = {"_raw": call.get("arguments")}
                result = environment.execute(call.get("name", ""), arguments, table, unit)
                call_log.append({
                    "round": round_index + 1,
                    "callId": call.get("call_id"),
                    "name": call.get("name"),
                    "arguments": arguments,
                    "result": result,
                })
                input_items.append({
                    "type": "function_call_output",
                    "call_id": call.get("call_id"),
                    "output": json.dumps(result, ensure_ascii=False),
                })
        else:
            raise RuntimeError("Maximum tool rounds exceeded")

        result = {
            "resourceVersion": "baseline" if use_baseline else "current",
            "responseId": (final_response or {}).get("id"),
            "outputText": extract_output_text((final_response or {}).get("output", [])),
            "output": (final_response or {}).get("output", []),
            "input": input_items,
            "toolCalls": call_log,
            "usage": (final_response or {}).get("usage"),
            "model": (final_response or {}).get("model", model),
            "mockState": environment.state,
            "requestLog": request_log,
        }
        session_id = safe_name(str(body.get("sessionId") or secrets.token_hex(8)))
        write_json(SESSIONS / f"{session_id}.json", {
            "savedAt": datetime.now().astimezone().isoformat(),
            "sessionId": session_id,
            **result,
        })
        result["sessionId"] = session_id
        return result

    def serve_static(self, path_text: str) -> None:
        relative = "index.html" if path_text in ("", "/") else path_text.lstrip("/")
        target = (WEB / relative).resolve()
        if not str(target).startswith(str(WEB.resolve())) or not target.is_file():
            self.send_error(404)
            return
        content = target.read_bytes()
        content_type = mimetypes.guess_type(target.name)[0] or "application/octet-stream"
        self.send_response(200)
        self.send_header("Content-Type", content_type + ("; charset=utf-8" if content_type.startswith("text/") else ""))
        self.send_header("Content-Length", str(len(content)))
        self.end_headers()
        self.wfile.write(content)


def main() -> None:
    host = "127.0.0.1"
    port = int(os.getenv("CV06_TEST_PORT", "8765"))
    server = ThreadingHTTPServer((host, port), Handler)
    url = f"http://{host}:{port}"
    print(f"CV06 AI test platform: {url}")
    if os.getenv("CV06_NO_BROWSER") != "1":
        try:
            webbrowser.open(url)
        except Exception:
            pass
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nStopped.")


if __name__ == "__main__":
    main()
