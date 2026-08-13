from __future__ import annotations

import copy
import json
import math
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any


G_PER_OZ = 28.349523125
KG_PER_LB = 0.45359237
CM_PER_INCH = 2.54
FIXED_AMOUNT_TOLERANCE = 0.05


class ToolExecutionError(ValueError):
    pass


def read_json(path: Path) -> Any:
    return json.loads(path.read_text(encoding="utf-8"))


def write_json(path: Path, value: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(value, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def convert_amount(amount: float, source_unit: str, target_unit: str) -> float | None:
    if source_unit == target_unit:
        return amount
    conversions = {
        ("g", "oz"): lambda x: x / G_PER_OZ,
        ("kg", "lb"): lambda x: x / KG_PER_LB,
        ("cm", "inch"): lambda x: x / CM_PER_INCH,
    }
    fn = conversions.get((source_unit, target_unit))
    return fn(amount) if fn else None


def matches_range(minimum: float, maximum: float, amount: float) -> bool:
    if math.isclose(minimum, maximum):
        return abs(minimum - amount) <= FIXED_AMOUNT_TOLERANCE
    return minimum <= amount <= maximum


def _celsius(value: float) -> int:
    return round((value - 32) * 5 / 9)


def calculate_cooking_params(table: list[dict[str, Any]], args: dict[str, Any], temperature_unit: str) -> dict[str, Any]:
    name = args.get("ingredientName")
    state = args.get("state")
    input_amount = args.get("amount")
    input_unit = args.get("unit")
    candidates: list[tuple[dict[str, Any], float | None]] = []

    for row in table:
        if row.get("ingredientName") != name or row.get("state") != state:
            continue
        amount_config = row.get("amount")
        if amount_config is None:
            candidates.append((row, None))
            continue
        if input_amount is None or input_unit is None:
            continue
        converted = convert_amount(float(input_amount), str(input_unit), str(amount_config.get("unit")))
        if converted is None:
            continue
        if matches_range(float(amount_config["min"]), float(amount_config["max"]), converted):
            candidates.append((row, converted))

    if not candidates:
        raise ToolExecutionError("No unique cooking parameter row matched the ingredient, state, amount, and unit.")

    if len(candidates) > 1:
        recommended = []
        for row, converted in candidates:
            range_config = (row.get("amount") or {}).get("range")
            if range_config and converted is not None and matches_range(
                float(range_config["min"]), float(range_config["max"]), converted
            ):
                recommended.append((row, converted))
        if len(recommended) != 1:
            raise ToolExecutionError("Multiple cooking parameter rows matched, but no unique recommended amount range matched.")
        candidates = recommended

    row, converted_amount = candidates[0]
    use_probe = args.get("useProbe")
    if use_probe is None:
        use_probe = bool(row.get("supportProbe"))
    if use_probe and not row.get("supportProbe"):
        raise ToolExecutionError("This ingredient row does not support probe cooking.")

    temperature = row.get("temperature") or {}
    result: dict[str, Any] = {
        "matchedIngredient": row.get("ingredientName"),
        "matchedState": row.get("state"),
        "matchedAmount": converted_amount,
        "matchedUnit": (row.get("amount") or {}).get("unit"),
        "cookingMode": row.get("cookingMode"),
        "temperature": temperature.get("defaultValue"),
        "minTemp": temperature.get("min"),
        "maxTemp": temperature.get("max"),
        "temperatureUnit": "F",
        "sourceRow": row,
    }
    if use_probe:
        result["probeParams"] = copy.deepcopy(row.get("probeParams"))
    else:
        time_config = row.get("time") or {}
        minimum = time_config.get("min")
        maximum = time_config.get("max")
        amount_config = row.get("amount") or {}
        amount_min = amount_config.get("min")
        amount_max = amount_config.get("max")
        if None in (minimum, maximum):
            seconds = None
        elif converted_amount is None or amount_min is None or amount_max is None or math.isclose(float(amount_min), float(amount_max)):
            seconds = round((float(minimum) + float(maximum)) / 2)
        else:
            ratio = (converted_amount - float(amount_min)) / (float(amount_max) - float(amount_min))
            ratio = min(1.0, max(0.0, ratio))
            seconds = round(float(minimum) + ratio * (float(maximum) - float(minimum)))
        result["timeSeconds"] = seconds
        result["timeRangeSeconds"] = {"min": minimum, "max": maximum}

    if temperature_unit.upper() == "C":
        for key in ("temperature", "minTemp", "maxTemp"):
            if result.get(key) is not None:
                result[key] = _celsius(float(result[key]))
        if result.get("probeParams", {}).get("temperature") is not None:
            result["probeParams"]["temperature"] = _celsius(float(result["probeParams"]["temperature"]))
        result["temperatureUnit"] = "C"
    return result


@dataclass
class MockEnvironment:
    state: dict[str, Any]
    reminders: list[dict[str, Any]]

    @classmethod
    def from_payload(cls, payload: dict[str, Any] | None) -> "MockEnvironment":
        defaults = {
            "globalStatus": "online",
            "cookingStage": 0,
            "setParams": [],
            "probeStatus": "connected",
            "ovenLight": False,
            "volume": 50,
            "systemSound": True,
            "conversationIdleSecond": 30,
        }
        if payload:
            defaults.update(payload)
        return cls(defaults, [])

    def execute(self, name: str, args: dict[str, Any], table: list[dict[str, Any]], temperature_unit: str) -> dict[str, Any]:
        try:
            if name == "calc_cooking_params":
                data = calculate_cooking_params(table, args, temperature_unit)
            elif name == "get_device_status":
                data = copy.deepcopy(self.state)
            elif name == "set_cooking_params":
                params = args.get("setParams", args)
                self.state.update({"globalStatus": "cooking", "cookingStage": 1, "setParams": params})
                data = {"simulated": True, "deviceCommandSent": False, "state": self.state}
            elif name == "pause_cooking":
                self.state["globalStatus"] = "paused"
                data = {"simulated": True, "state": self.state}
            elif name == "resume_cooking":
                self.state["globalStatus"] = "cooking"
                data = {"simulated": True, "state": self.state}
            elif name == "stop_cooking":
                self.state.update({"globalStatus": "online", "cookingStage": 0, "setParams": []})
                data = {"simulated": True, "state": self.state}
            elif name == "modify_setting":
                self.state.update(args)
                data = {"simulated": True, "state": self.state}
            elif name == "create_recipe":
                data = {"simulated": True, "recipe": args, "savedToApp": False}
            elif name == "get_current_time":
                now = datetime.now(timezone.utc)
                data = {"timestamp": int(now.timestamp() * 1000), "isoTime": now.isoformat()}
            elif name == "add_reminder":
                reminder = {"id": len(self.reminders) + 1, **args}
                self.reminders.append(reminder)
                data = reminder
            elif name == "query_reminder":
                data = copy.deepcopy(self.reminders)
            elif name == "delete_reminder":
                reminder_id = args.get("id") or args.get("reminderId")
                before = len(self.reminders)
                self.reminders = [r for r in self.reminders if r.get("id") != reminder_id]
                data = {"deleted": before != len(self.reminders)}
            elif name == "delete_all_reminders":
                count = len(self.reminders)
                self.reminders.clear()
                data = {"deletedCount": count}
            elif name == "search_faq":
                data = {"simulated": True, "answer": "FAQ service is disabled in the independent test platform.", "query": args}
            elif name == "close_session":
                data = {"closed": True, "simulated": True}
            else:
                data = {"simulated": True, "tool": name, "arguments": args}
            return {"success": True, "message": None, "data": data}
        except ToolExecutionError as exc:
            return {"success": False, "message": str(exc), "data": None}


def extract_output_text(output: list[dict[str, Any]]) -> str:
    texts: list[str] = []
    for item in output:
        if item.get("type") != "message":
            continue
        for content in item.get("content", []):
            if content.get("type") == "output_text" and content.get("text"):
                texts.append(content["text"])
    return "\n".join(texts)


def tool_calls(output: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return [item for item in output if item.get("type") == "function_call"]

