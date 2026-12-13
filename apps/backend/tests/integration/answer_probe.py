"""Loopback-only observation of synthetic deployment calls in the disposable network namespace."""

import json
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from threading import Thread

import httpx

MODEL = "qwen3:4b"
DIGEST = "359d7dd4bcdab3d86b87d73ac27966f4dbb9f5efdfcc75d34a8764a09474fae7"


def verify_model(client):
    tags = client.get("/api/tags").raise_for_status().json()["models"]
    model = next((m for m in tags if m["name"] == MODEL), None)
    assert (
        model
        and model["digest"] == DIGEST
        and model["details"]["quantization_level"] == "Q4_K_M"
    )
    info = client.post("/api/show", json={"model": MODEL}).raise_for_status().json()
    assert (
        not info.get("remote_host")
        and info["model_info"]["qwen3.context_length"] >= 8192
    )
    return any(
        m["digest"] == DIGEST
        for m in client.get("/api/ps").raise_for_status().json()["models"]
    )


class Probe:
    def __init__(self, client):
        self.client = client
        self.allowed = {}
        self.calls = []
        self.errors = []
        self.mode = "real"

    def dispatch(self, path, body):
        if body.get("model") != MODEL or path not in ("/api/show", "/api/chat"):
            raise ValueError("unexpected request")
        if path == "/api/show":
            if self.client is None:
                return httpx.Response(
                    200, json={"capabilities": ["completion", "tools"]}
                )
            return self.client.post(path, json={"model": MODEL})
        data = json.loads(body["messages"][1]["content"])
        selected = {e["chunk_id"] for e in data["evidence"]}
        if not selected or not selected <= self.allowed.keys():
            raise ValueError("unauthorized evidence")
        for e in data["evidence"]:
            if e["content"] != self.allowed[e["chunk_id"]]:
                raise ValueError("unexpected source")
        assert body["think"] is False and body["stream"] is False
        assert body["truncate"] is False and body["shift"] is False
        assert (
            body["options"]["num_ctx"] == 8192
            and body["options"]["num_predict"] == 1000
        )
        assert body["format"]["type"] == "object"
        call = {"selected": sorted(selected)}
        self.calls.append(call)
        if self.mode == "outage":
            return httpx.Response(503, json={"error": "fixture_unavailable"})
        if self.mode == "invalid":
            return httpx.Response(
                200,
                json={
                    "done": True,
                    "message": {"role": "assistant", "content": "malformed_fixture"},
                },
            )
        if self.mode == "fixture":
            key = data["evidence"][0]["evidence_id"]
            answer = {
                "answer_status": "ANSWERED",
                "answer": f"Fixture [{key}]",
                "citations": [key],
            }
            return httpx.Response(
                200,
                json={
                    "done": True,
                    "message": {"role": "assistant", "content": json.dumps(answer)},
                },
            )
        response = self.client.post(path, json=body)
        if response.is_success:
            payload = response.json()
            assert not payload["message"].get("thinking")
            call.update(
                prompt=payload["prompt_eval_count"], output=payload["eval_count"]
            )
            assert call["prompt"] + 1000 <= 8192 and call["output"] <= 1000
        return response


@contextmanager
def observe(probe, port=11435):
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def do_POST(self):
            try:
                body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                response = probe.dispatch(self.path, body)
            except Exception as error:
                probe.errors.append(type(error).__name__)
                self.send_error(502)
                return
            self.send_response(response.status_code)
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            self.wfile.write(response.content)

    with ThreadingHTTPServer(("127.0.0.1", port), Handler) as server:
        thread = Thread(target=server.serve_forever)
        thread.start()
        try:
            yield server.server_port
        finally:
            server.shutdown()
            thread.join()
