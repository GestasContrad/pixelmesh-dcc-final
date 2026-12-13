import json
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from types import SimpleNamespace

from functions.lambda_function import lambda_handler


class LambdaHTTPHandler(BaseHTTPRequestHandler):
    def _send_json(self, status_code: int, raw_body: str) -> None:
        encoded = raw_body.encode("utf-8")
        self.send_response(status_code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(encoded)))
        self.end_headers()
        self.wfile.write(encoded)

    def do_GET(self) -> None:
        if self.path == "/health":
            self._send_json(200, json.dumps({"status": "ok", "runtime": "local-lambda"}))
            return
        self._send_json(
            405,
            json.dumps({"error": "METHOD_NOT_ALLOWED", "message": "Use POST /invoke"}),
        )

    def do_POST(self) -> None:
        if self.path != "/invoke":
            self._send_json(
                404,
                json.dumps({"error": "NOT_FOUND", "message": "Endpoint not found"}),
            )
            return

        content_length = int(self.headers.get("Content-Length", "0"))
        body_bytes = self.rfile.read(content_length) if content_length > 0 else b""
        event = {
            "httpMethod": "POST",
            "path": "/invoke",
            "headers": dict(self.headers.items()),
            "body": body_bytes.decode("utf-8", errors="replace"),
        }
        context = SimpleNamespace(
            function_name="pixelmesh-notification",
            memory_limit_in_mb=128,
        )
        result = lambda_handler(event, context)
        self._send_json(result["statusCode"], result["body"])

    def log_message(self, format: str, *args) -> None:
        return


def main() -> None:
    server = ThreadingHTTPServer(("0.0.0.0", 8080), LambdaHTTPHandler)
    print("Local Lambda runner listening on port 8080...", flush=True)
    server.serve_forever()


if __name__ == "__main__":
    main()
