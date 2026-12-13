"""Synthetic OpenAI-compatible server for the isolated onboarding network."""
from http.server import BaseHTTPRequestHandler, HTTPServer
import json


class Handler(BaseHTTPRequestHandler):
    def authorized(self):
        if self.headers.get("Authorization") == "Bearer synthetic-local-key":
            return True
        self.send_error(401)
        return False

    def do_GET(self):
        if self.path != "/v1/models" or not self.authorized():
            return
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.end_headers()
        self.wfile.write(b'{"data":[{"id":"first-model"},{"id":"local/qwen:7b"}]}')

    def do_POST(self):
        if self.path != "/v1/chat/completions" or not self.authorized():
            return
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        if body["model"] != "local/qwen:7b":
            self.send_error(400)
            return
        self.send_response(200)
        streaming = body.get("stream")
        self.send_header("Content-Type", "text/event-stream" if streaming else "application/json")
        self.end_headers()
        choice = {"index": 0, "finish_reason": "stop",
                  "delta" if streaming else "message": {"role": "assistant", "content": "Local routing confirmed."}}
        data = {"id": "chatcmpl-fixture", "created": 1791000000, "model": body["model"],
                "object": "chat.completion.chunk" if streaming else "chat.completion", "choices": [choice]}
        payload = json.dumps(data).encode()
        self.wfile.write(b"data: " + payload + b"\n\ndata: [DONE]\n\n" if streaming else payload)


HTTPServer(("0.0.0.0", 11434), Handler).serve_forever()
