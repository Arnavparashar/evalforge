from collections.abc import Iterator

import pytest
from sdk_fakes import FakeSender

from evalforge import _tracing


@pytest.fixture(autouse=True)
def _reset_sdk() -> Iterator[None]:
    yield
    _tracing.shutdown(timeout_s=0)
    _tracing._client = None


@pytest.fixture
def sender() -> FakeSender:
    sender = FakeSender()
    _tracing.init(api_key="ef_test", sender=sender, flush_interval=0.01)
    return sender
