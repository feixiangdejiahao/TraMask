"""Manual, post-selection execution of the five distinct guarded calls and three controls of S030."""

import json
import httpx
from httpx._content import IteratorByteStream

CT = {"Content-Type": "multipart/mixed; boundary=BOUNDARY"}


def run(site, response, parts=False):
    before = [response.is_stream_consumed, response.is_closed]
    try:
        if parts:
            [p.content for p in response.iter_multipart()]
        else:
            list(response.iter_multipart())
        event = "normal"
    except (httpx.DecodingError, httpx.StreamConsumed, ValueError) as error:
        event = type(error).__name__
    print(
        json.dumps(
            dict(
                site=site,
                before=before,
                event=event,
                consumed=response.is_stream_consumed,
                closed=response.is_closed,
            )
        )
    )


def chunks(body, n):
    for i in range(0, len(body), n):
        yield body[i : i + n]


def streaming(source):
    return httpx.Response(200, headers=CT, stream=IteratorByteStream(source))


run("U8#5", streaming(iter([b"--BOUNDARY--\r\n"])))
run(
    "U9#6",
    streaming(
        chunks(
            b"--BOUNDARY\r\nContent-Type: text/plain\r\n\r\nhello\r\n--BOUNDARY--\r\n",
            3,
        )
    ),
)
run(
    "U11#11", streaming(chunks(b"--BOUNDARY\r\n\r\nhello\r\n--BOUNDARY--\r\n", 5)), True
)
run(
    "U11#52",
    httpx.Response(
        200,
        headers=CT,
        content=b"--BOUNDARYx\r\n--BOUNDARY\r\n\r\nx\r\n--BOUNDARY--\r\n",
    ),
)
for bad in (b"no colon\r\n", b": v\r\n", b"  lead\r\n", b"X: v\r\n\t\r\n"):
    run(
        "U11#61",
        httpx.Response(
            200,
            headers=CT,
            content=b"--BOUNDARY\r\n" + bad + b"\r\nbody\r\n--BOUNDARY--\r\n",
        ),
    )
for body in (
    b"",
    b"no delim",
    b"--BOUNDARY\r\n\r\nx",
    b"--BOUNDARY\r\n\r\nx\r\n--BOUNDARY",
):
    run("U11#70", httpx.Response(200, headers=CT, content=body))
run("U7#15", httpx.Response(200, content=b"--BOUNDARY\r\n\r\nx\r\n--BOUNDARY--\r\n"))
run("U8#14", streaming(iter([b""])))
