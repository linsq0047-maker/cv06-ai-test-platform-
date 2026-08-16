from __future__ import annotations

import json
import mimetypes
import os
import re
import secrets
import sys
import webbrowser
from datetime import datetime
from http.server import ThreadingHTTPServer, BaseHTTPRequestHandler
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlparse

from core import MockEnvironment, extract_output_text, read_json, tool_calls, write_json
from realtime_client import RealtimeConnectionError, build_realtime_url, connect_realtime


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


SUPPORTED_REALTIME_MODELS = {"gpt-realtime-2", "gpt-realtime-2.1"}


def normalize_messages(items: list[Any]) -> list[dict[str, str]]:
    messages: list[dict[str, str]] = []
    for item in items:
        if not isinstance(item, dict) or item.get("role") not in {"user", "assistant"}:
            continue
        content = item.get("content")
        if isinstance(content, str):
            text = content
        elif isinstance(content, list):
            parts: list[str] = []
            for part in content:
                if isinstance(part, dict) and isinstance(part.get("text"), str):
                    parts.append(part["text"])
            text = "\n".join(parts)
        else:
            continue
        if text.strip():
            messages.append({"role": item["role"], "content": text})
    return messages


def realtime_error_message(event: dict[str, Any]) -> str:
    error = event.get("error") or {}
    message = error.get("message") or event.get("message") or "Unknown Realtime API error"
    code = error.get("code")
    return f"{message} (code={code})" if code else str(message)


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
        if model not in SUPPORTED_REALTIME_MODELS:
            supported = ", ".join(sorted(SUPPORTED_REALTIME_MODELS))
            raise ValueError(f"Unsupported model '{model}'. Choose one of: {supported}.")
        api_base = str(body.get("apiBase") or settings["apiBase"])
        use_baseline = bool(body.get("baseline", False))
        instructions = resource_path("prompt", unit, use_baseline).read_text(encoding="utf-8")
        tools = load_tools(unit, use_baseline)
        table = read_json(resource_path("table", baseline=use_baseline))
        raw_input = body.get("input") or []
        if not isinstance(raw_input, list):
            raise ValueError("input must be an array")
        messages = normalize_messages(raw_input)
        environment = MockEnvironment.from_payload(body.get("mockState"))
        max_rounds = int(body.get("maxToolRounds") or settings["maxToolRounds"])
        auto_execute = bool(body.get("autoExecuteTools", True))
        reasoning_effort = str(body.get("reasoningEffort") or settings.get("reasoningEffort") or "low")
        tool_choice = body.get("toolChoice", settings["toolChoice"])
        parallel_tool_calls = bool(body.get("parallelToolCalls", settings["parallelToolCalls"]))
        request_log: list[dict[str, Any]] = []
        call_log: list[dict[str, Any]] = []
        all_output: list[dict[str, Any]] = []
        final_response: dict[str, Any] = {}

        def log_and_send(connection: Any, event: dict[str, Any], round_number: int | None = None) -> None:
            entry: dict[str, Any] = {"direction": "client", "event": event}
            if round_number is not None:
                entry["round"] = round_number
            request_log.append(entry)
            connection.send_json(event)

        def receive_event(connection: Any) -> dict[str, Any]:
            event = connection.receive_json()
            request_log.append({"direction": "server", "event": event})
            if event.get("type") == "error":
                raise RealtimeConnectionError(realtime_error_message(event))
            return event

        def wait_for(connection: Any, event_type: str) -> dict[str, Any]:
            while True:
                event = receive_event(connection)
                if event.get("type") == event_type:
                    return event

        try:
            with connect_realtime(api_base, api_key, model) as connection:
                wait_for(connection, "session.created")
                session_update = {
                    "type": "session.update",
                    "session": {
                        "type": "realtime",
                        "model": model,
                        "output_modalities": ["text"],
                        "instructions": instructions,
                        "tools": tools,
                        "tool_choice": tool_choice,
                        "parallel_tool_calls": parallel_tool_calls,
                        "reasoning": {"effort": reasoning_effort},
                    },
                }
                log_and_send(connection, session_update)
                wait_for(connection, "session.updated")

                for message in messages:
                    content_type = "input_text" if message["role"] == "user" else "output_text"
                    log_and_send(connection, {
                        "type": "conversation.item.create",
                        "item": {
                            "type": "message",
                            "role": message["role"],
                            "content": [{"type": content_type, "text": message["content"]}],
                        },
                    })

                for round_index in range(max_rounds + 1):
                    round_number = round_index + 1
                    log_and_send(connection, {
                        "type": "response.create",
                        "response": {"output_modalities": ["text"]},
                    }, round_number)
                    while True:
                        event = receive_event(connection)
                        if event.get("type") != "response.done":
                            continue
                        final_response = event.get("response") or {}
                        status = final_response.get("status")
                        if status == "failed":
                            details = final_response.get("status_details") or {}
                            error = details.get("error") or details
                            message = error.get("message") if isinstance(error, dict) else str(error)
                            raise RealtimeConnectionError(message or "Realtime response failed.")
                        break

                    output = final_response.get("output") or []
                    all_output.extend(output)
                    calls = tool_calls(output)
                    if not calls or not auto_execute:
                        break
                    if round_index >= max_rounds:
                        raise RuntimeError("Maximum tool rounds exceeded")
                    for call in calls:
                        try:
                            arguments = json.loads(call.get("arguments") or "{}")
                        except json.JSONDecodeError:
                            arguments = {"_raw": call.get("arguments")}
                        result = environment.execute(call.get("name", ""), arguments, table, unit)
                        call_log.append({
                            "round": round_number,
                            "callId": call.get("call_id"),
                            "name": call.get("name"),
                            "arguments": arguments,
                            "result": result,
                        })
                        log_and_send(connection, {
                            "type": "conversation.item.create",
                            "item": {
                                "type": "function_call_output",
                                "call_id": call.get("call_id"),
                                "output": json.dumps(result, ensure_ascii=False),
                            },
                        }, round_number)
        except (OSError, RealtimeConnectionError) as exc:
            raise RuntimeError(f"OpenAI Realtime API connection failed: {exc}") from exc

        output_text = extract_output_text(final_response.get("output") or [])
        if output_text:
            messages.append({"role": "assistant", "content": output_text})

        result = {
            "resourceVersion": "baseline" if use_baseline else "current",
            "responseId": final_response.get("id"),
            "outputText": output_text,
            "output": all_output,
            "input": messages,
            "toolCalls": call_log,
            "usage": final_response.get("usage"),
            "model": final_response.get("model", model),
            "reasoningEffort": reasoning_effort,
            "transport": "realtime-websocket",
            "realtimeUrl": build_realtime_url(api_base, model),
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
