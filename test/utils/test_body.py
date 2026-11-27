from collections.abc import Iterator

import pytest
from starlette.requests import Request

from server.utils.body import read_with_limit
from server.utils.problem import PayloadTooLarge

pytestmark = pytest.mark.anyio


def _request(chunks: list[bytes], received: list[int]) -> Request:
    """Request streaming `chunks` without a Content-Length, recording how many were read"""
    messages: Iterator[bytes] = iter(chunks)

    async def receive() -> dict:
        received.append(1)
        chunk = next(messages)
        return {'type': 'http.request', 'body': chunk, 'more_body': len(received) < len(chunks)}

    return Request({'type': 'http', 'method': 'POST', 'headers': []}, receive)


async def test_reads_whole_body_within_limit():
    received: list[int] = []

    assert await read_with_limit(_request([b'ab', b'cd'], received), 4) == b'abcd'


async def test_stops_at_the_first_chunk_past_the_limit():
    received: list[int] = []

    with pytest.raises(PayloadTooLarge, match='JSON body exceeds 4 bytes'):
        await read_with_limit(_request([b'abc', b'de', b'f' * 1000, b'g'], received), 4, 'JSON body')

    assert len(received) == 2
