from __future__ import annotations

from collections.abc import Iterator

import pytest
from archive_common import http
from tenacity import wait_none


@pytest.fixture(scope="session", autouse=True)
def no_retry_backoff() -> Iterator[None]:
    """``http.request`` retries as many times as ever, without waiting in between."""
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(http, "wait_exponential_jitter", lambda **_: wait_none())
        yield
