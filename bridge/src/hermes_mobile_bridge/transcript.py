"""Read-only mobile projection of gateway TranscriptMessage, never model payload decoding.

Producer: tui_gateway/contracts/common.py::TranscriptMessage and
session_history._history_to_messages. Desktop hydration honors display_content,
hidden/model_only and machine notices. Only typed visible text crosses this seam;
reasoning, tool payloads and arbitrary display_metadata never do.
"""
import json

NOTICE_TEXT = {
    "model_switch": "model changed",
    "auto_continue": "resumed interrupted turn",
    "personality_switch": "personality changed",
    "async_delegation_complete": "background agent work finished",
    "process_complete": "background process finished",
    "failed_turn": "turn failed",
}


def visible_parts(value):
    """Concatenate explicit text blocks; never stringify objects or decode prose JSON."""
    if isinstance(value, str):
        return value
    if isinstance(value, list):
        return "".join(visible_parts(part) for part in value if isinstance(part, dict))
    if isinstance(value, dict) and value.get("type") in {"text", "input_text", "output_text"}:
        text = value.get("text")
        return text if isinstance(text, str) else ""
    return ""


def display_metadata(value):
    # Desktop explicitly supports this legacy producer-owned JSON boundary.
    if isinstance(value, str):
        try:
            value = json.loads(value)
        except (ValueError, RecursionError):
            return {}
    return value if isinstance(value, dict) else {}


def project_message(message):
    if not isinstance(message, dict) or message.get("role") not in {"user", "assistant", "system", "tool"}:
        return None
    role = message["role"]
    result = {"id": message.get("row_id"), "role": role, "text": ""}
    kind = message.get("display_kind")
    kind = kind if isinstance(kind, str) else None
    if kind is not None:
        result["display_kind"] = kind
    metadata = display_metadata(message.get("display_metadata"))
    model_only = metadata.get("model_only") is True
    if kind == "hidden" or model_only or message.get("hidden") is True:
        result["hidden"] = True
        if model_only:
            result["display_metadata"] = {"model_only": True}
        return result
    if kind in NOTICE_TEXT:
        # Bounded notice labels rather than raw model-facing wrappers/error/tool descriptions.
        result["text"] = NOTICE_TEXT[kind]
        if kind in {"async_delegation_complete", "process_complete"}:
            text = metadata.get("display_text")
            count = metadata.get("task_count")
            if isinstance(text, str) and text.strip():
                result["text"] = text
            elif kind == "async_delegation_complete" and type(count) is int and count >= 0:
                result["text"] = f"{count} background agent{'s' if count != 1 else ''} finished"
        if isinstance(metadata.get("display_text"), str) and metadata["display_text"].strip():
            result["display_metadata"] = {"display_text": result["text"]}
        elif kind == "async_delegation_complete" and type(metadata.get("task_count")) is int and metadata["task_count"] >= 0:
            result["display_metadata"] = {"task_count": metadata["task_count"]}
        return result
    if role in {"tool", "system"}:
        return result
    if "display_content" in message:
        value = message["display_content"]
    elif isinstance(message.get("text"), str):
        # Canonical text is already display-projected (e.g. /skill, /steer).
        value = message["text"]
    else:
        value = message.get("content")
    result["text"] = visible_parts(value)
    return result
