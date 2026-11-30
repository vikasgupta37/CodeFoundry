"""Private bounded HTTP worker. Errors only expose status/type, never response bodies."""
import json
import os
import sys
import urllib.error
import urllib.request


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args):
        return None


def main():
    req = json.load(sys.stdin.buffer)
    request = urllib.request.Request(req["url"], data=json.dumps(req["body"]).encode(),
                                     headers={"Content-Type": "application/json",
                                              "Authorization": "Bearer " + os.environ["CF_REQUEST_KEY"]})
    try:
        with urllib.request.build_opener(NoRedirect).open(request, timeout=req["timeout"]) as response:
            data = response.read(2_000_001)
        if len(data) > 2_000_000:
            raise ValueError("Response too large")
        sys.stdout.buffer.write(data)
    except Exception as exc:
        print(f"Provider request failed ({type(exc).__name__}, HTTP {getattr(exc, 'code', 'unknown')})", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
