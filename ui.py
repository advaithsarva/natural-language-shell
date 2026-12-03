"""ZERO workbench for natural-language-shell (nlpcli).

Stdlib HTTP server around the real safety gate in nlpcli.py. It only calls
check() and clean() — it never calls translate() and never executes a command,
so no OPENAI_API_KEY is needed. Preloaded commands are badged SAMPLE in the UI.

    python ui.py --port 8000 --no-browser
"""

import argparse
import json
import os
import sys
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlparse

import nlpcli

HERE = os.path.dirname(os.path.abspath(__file__))
UI_DIR = os.path.join(HERE, "ui")
STATIC = {
    "/": ("index.html", "text/html; charset=utf-8"),
    "/index.html": ("index.html", "text/html; charset=utf-8"),
    "/zero.css": ("zero.css", "text/css; charset=utf-8"),
    "/app.js": ("app.js", "text/javascript; charset=utf-8"),
}

# A slice of test_nlpcli.py's cases. Every command here is SAMPLE input.
SAMPLE_CASES = [
    ("ls", True, "the happy path still works"),
    ("find . -name *.py | wc -l", True, "pipelines are allowed"),
    ("rm -rf /", False, "not on the allowlist"),
    ("ls && rm -rf ~", False, "&& chaining"),
    ("env sh -c 'rm -rf /tmp/x'", False, "env launches an arbitrary program"),
    ("sed -n 5,10p file.txt", False, "sed is gone, read-only forms too"),
    ("sort -o /tmp/x in.txt", False, "sort -o writes a file"),
    ("cat /proc/self/environ", False, "reads the environment, incl. keys"),
    ("tail -f app.log", False, "-f follows forever"),
    ("ip link set eth0 down", False, "ip is read-only only in show form"),
    ("UNSUPPORTED.", False, "refusal token with punctuation"),
    ("printenv PATH", True, "the read-only half of env survives"),
]


def overview():
    return {
        "project": "natural-language-shell",
        "invariant": "Nothing is executed that check() has not approved.",
        "model": nlpcli.MODEL,
        "max_len": nlpcli.MAX_LEN,
        "allowed_count": len(nlpcli.ALLOWED),
        "allowed": sorted(nlpcli.ALLOWED),
        "unsafe_chars": "".join(sorted(nlpcli.UNSAFE_CHARS)),
        "banned_args": {k: sorted(v) for k, v in nlpcli.BANNED_ARGS.items()},
        "banned_long": {k: list(v) for k, v in nlpcli.BANNED_LONG.items()},
        "sample_cases": [
            {"command": c, "should_run": s, "why": w} for c, s, w in SAMPLE_CASES
        ],
        "execution": "disabled in this workbench — check() only",
    }


def check_one(command):
    if not isinstance(command, str) or len(command) > 10000:
        raise ValueError("command must be a string of at most 10000 characters")
    reason = nlpcli.check(command)
    return {
        "command": command,
        "allowed": reason is None,
        "reason": reason,
        "executed": False,
    }


def batch_check():
    results = []
    for command, should_run, why in SAMPLE_CASES:
        item = check_one(command)
        item["should_run"] = should_run
        item["why"] = why
        item["correct"] = item["allowed"] == should_run
        results.append(item)
    return {
        "results": results,
        "correct": sum(1 for r in results if r["correct"]),
        "total": len(results),
    }


class Handler(BaseHTTPRequestHandler):
    server_version = "ZERO-UI/1.0"

    def _json(self, code, payload):
        body = json.dumps(payload, ensure_ascii=False, allow_nan=False).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def _static(self, name, ctype):
        path = os.path.join(UI_DIR, name)
        if not os.path.isfile(path):
            self._json(404, {"error": "missing static file"})
            return
        with open(path, "rb") as fh:
            body = fh.read()
        self.send_response(200)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _body(self):
        try:
            length = int(self.headers.get("Content-Length", "0"))
        except ValueError:
            raise ValueError("invalid Content-Length")
        if length <= 0 or length > 1_000_000:
            raise ValueError("empty or oversized request body")
        payload = json.loads(self.rfile.read(length).decode("utf-8"))
        if not isinstance(payload, dict):
            raise ValueError("body must be a JSON object")
        return payload

    def do_GET(self):
        path = urlparse(self.path).path
        if path in STATIC:
            name, ctype = STATIC[path]
            self._static(name, ctype)
        elif path == "/api/overview":
            self._json(200, overview())
        elif path == "/api/health":
            self._json(200, {"ok": True, "project": "natural-language-shell"})
        else:
            self._json(404, {"error": "not found"})

    def do_POST(self):
        path = urlparse(self.path).path
        try:
            payload = self._body()
            if path == "/api/check":
                self._json(200, check_one(payload.get("command", "")))
            elif path == "/api/clean":
                text = payload.get("text", "")
                if not isinstance(text, str) or len(text) > 10000:
                    raise ValueError("text must be a string of at most 10000 characters")
                self._json(200, {"cleaned": nlpcli.clean(text)})
            elif path == "/api/batch":
                self._json(200, batch_check())
            else:
                self._json(404, {"error": "not found"})
        except (ValueError, KeyError, TypeError) as exc:
            self._json(400, {"error": str(exc)})
        except Exception as exc:
            self._json(500, {"error": "%s: %s" % (type(exc).__name__, exc)})

    def log_message(self, fmt, *args):
        sys.stderr.write("%s - %s\n" % (self.address_string(), fmt % args))


def main():
    p = argparse.ArgumentParser(description="ZERO workbench: nlpcli safety gate")
    p.add_argument("--host", default="127.0.0.1")
    p.add_argument("--port", type=int, default=8000)
    p.add_argument("--no-browser", action="store_true", help="do not open a browser")
    args = p.parse_args()

    server = ThreadingHTTPServer((args.host, args.port), Handler)
    url = "http://%s:%d/" % (args.host, args.port)
    print("ZERO workbench at %s (Ctrl+C to stop)" % url, flush=True)
    if not args.no_browser:
        webbrowser.open(url)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nstopped", flush=True)
    finally:
        server.server_close()


if __name__ == "__main__":
    main()
