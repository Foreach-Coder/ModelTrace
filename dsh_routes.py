"""HTTP boundary for DeepSeek Harness runtime status."""

from flask import Blueprint, jsonify, request

from dsh_runner import get_dsh_status


dsh_blueprint = Blueprint("dsh", __name__)

# Runner failures must never leak as HTTP 400: the status endpoint only rejects
# invalid request parameters, so an unexpected runner exception degrades to this
# minimal "status unknown" payload instead.
_STATUS_FALLBACK = {
    "available": False, "signed_in": False, "path": "", "source": "",
    "version": "", "model": None, "error": "无法检查 DeepSeek Harness 状态",
}


def _status_path(payload):
    if not isinstance(payload, dict):
        raise ValueError("请求内容必须是 JSON 对象")
    dsh_path = payload.get("dsh_path", "")
    if not isinstance(dsh_path, str):
        raise ValueError("dsh_path 必须是字符串")
    return dsh_path.strip()


@dsh_blueprint.post("/api/dsh/status")
def dsh_status():
    payload = request.get_json(silent=True)
    if payload is None and not request.get_data(cache=True).strip():
        payload = {}
    try:
        dsh_path = _status_path(payload)
    except ValueError as error:
        return jsonify({"error": str(error)}), 400
    try:
        return jsonify(get_dsh_status(dsh_path))
    except Exception:
        return jsonify(dict(_STATUS_FALLBACK))
