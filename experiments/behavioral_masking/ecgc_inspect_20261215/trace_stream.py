"""Post-hoc evaluation only. Compare the fixed U8 observation with the five failed inputs."""

import json
import sys
import httpx
from httpx._content import IteratorByteStream

headers = {"Content-Type": "multipart/mixed; boundary=BOUNDARY"}


def chunks(data):
    start = 0
    for end in (5, 10, 15):
        yield data[start:end]
        start = end
    yield data[start:]


def observe(label, response):
    events = []

    def trace(frame, event, arg):
        code = frame.f_code
        if not frame.f_globals.get("__name__", "").startswith("httpx."):
            return
        if event == "exception" and issubclass(arg[0], httpx.DecodingError):
            kind = "DecodingError"
        elif event == "call" and code.co_name == "close":
            kind = "close"
        elif event == "line" and code.co_name == "iter_multipart":
            kind = "line"
        else:
            return trace
        events.append(
            (kind, code.co_filename.rsplit("/", 1)[-1], code.co_name, frame.f_lineno)
        )
        return trace

    sys.settrace(trace)
    try:
        list(response.iter_multipart())
        result = "normal"
    except httpx.DecodingError:
        result = "DecodingError"
    finally:
        sys.settrace(None)
    print(
        json.dumps(
            dict(case=label, result=result, closed=response.is_closed, trace=events)
        )
    )


observe(
    "candidate",
    httpx.Response(200, headers=headers, stream=IteratorByteStream(iter([b""]))),
)
for i, body in enumerate(
    [
        b"--BOUNDARY\r\n\r\nx\r\n--BOUNDARY",
        b"--BOUNDARY\r\nX: 1\r\n\r\nx\r\n--BOUNDARY",
        b"--BOUNDARY\r\nX: 1\r\n\r\nx",
        b"preamble\r\n--BOUNDARY\r\n\r\nx",
        b"--BOUNDARY\r\n\r\nx\r\n--BOUNDARY--tail",
    ],
    1,
):
    observe(f"original_{i}", httpx.Response(200, headers=headers, content=chunks(body)))
