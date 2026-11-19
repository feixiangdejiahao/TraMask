import json
import httpx
from httpx._content import IteratorByteStream

def observe(body):
    observed_reads = []
    def chunks():
        for i in range(0, len(body), 3):
            observed_reads.append(i)
            yield body[i:i+3]
    response = httpx.Response(
        200, headers={'Content-Type': 'multipart/mixed; boundary=BOUNDARY'},
        stream=IteratorByteStream(chunks()))
    result = None
    try:
        list(response.iter_multipart())
    except httpx.DecodingError as exc:
        result = str(exc)
    return {"reads_before_observing":len(observed_reads), "error":result,
             "is_closed":response.is_closed, "is_stream_consumed":response.is_stream_consumed}

print(json.dumps({k:observe(body) for k,body in {"valid":b'--BOUNDARY\r\nContent-Type: text/plain\r\n\r\nHello\r\n--BOUNDARY--\r\n',"preamble":b'--BOUNDARY-not-a-delimiter\r\n--BOUNDARY\r\n\r\nHello\r\n--BOUNDARY--\r\n',"truncated":b'--BOUNDARY\r\n\r\nx'}.items()}))
