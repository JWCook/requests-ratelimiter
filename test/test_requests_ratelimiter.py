"""
General rate-limiting behavior is covered by pyrate-limiter unit tests. These tests should cover
additional behavior specific to requests-ratelimiter.
"""

import pickle
from threading import Thread
from time import sleep
from unittest.mock import MagicMock, patch

import pytest
from pyrate_limiter import (
    Duration,
    InMemoryBucket,
    Limiter,
    Rate,
    SQLiteBucket,
)
from requests import PreparedRequest, Session, exceptions
from requests_cache import CacheMixin

from requests_ratelimiter import HostBucketFactory, LimiterMixin, LimiterSession
from requests_ratelimiter.requests_ratelimiter import _convert_rate, _get_valid_kwargs
from test.conftest import (
    MOCKED_URL,
    MOCKED_URL_429,
    MOCKED_URL_500,
    MOCKED_URL_ALT_HOST,
    get_mock_session,
    mount_mock_adapter,
    SQLITE_BUCKET_KWARGS,
)

patch_sleep = patch('pyrate_limiter.limiter.sleep', side_effect=sleep)


class CustomSession(LimiterMixin, Session):
    """Custom Session that adds an extra class attribute"""

    def __init__(self, *args, flag: bool = False, **kwargs):
        super().__init__(*args, **kwargs)
        self.flag = flag


@patch_sleep
@pytest.mark.parametrize(
    'session_factory',
    [
        lambda: LimiterSession(per_second=5),
        lambda: CustomSession(per_second=5, flag=True),
    ],
)
def test_rate_limit_enforcement(mock_sleep, session_factory):
    session = mount_mock_adapter(session_factory())

    for _ in range(5):
        session.get(MOCKED_URL)
    assert mock_sleep.called is False

    session.get(MOCKED_URL)
    assert mock_sleep.called is True


def test_custom_session_preserves_attributes():
    session = CustomSession(per_second=5, flag=True)
    assert session.flag is True


@patch_sleep
def test_limiter_adapter(mock_sleep, limiter_adapter_session: tuple) -> None:
    session, adapter = limiter_adapter_session

    for _ in range(5):
        session.get(MOCKED_URL)
    assert mock_sleep.called is False

    session.get(MOCKED_URL)
    assert mock_sleep.called is True


@patch_sleep
def test_custom_limiter(mock_sleep):
    bucket = InMemoryBucket([Rate(5, Duration.SECOND)])
    limiter = Limiter(bucket)
    session = get_mock_session(limiter=limiter)

    for _ in range(5):
        session.get(MOCKED_URL)
    assert mock_sleep.called is False

    session.get(MOCKED_URL)
    assert mock_sleep.called is True


@patch_sleep
def test_custom_limiter__per_host(mock_sleep):
    factory = HostBucketFactory(rates=[Rate(5, Duration.SECOND)])
    limiter = Limiter(factory)
    session = get_mock_session(limiter=limiter, per_host=True)

    for _ in range(5):
        session.get(MOCKED_URL)
    assert mock_sleep.called is False

    # A different host should not be affected
    session.get(MOCKED_URL_ALT_HOST)
    assert mock_sleep.called is False

    session.get(MOCKED_URL)
    assert mock_sleep.called is True


@pytest.mark.parametrize(
    'session_kwargs, expect_warning',
    [
        ({'per_host': True}, True),
        ({'per_host': False}, False),
    ],
)
def test_custom_limiter__per_host_warning(caplog, session_kwargs, expect_warning):
    """Warn when a custom limiter without HostBucketFactory is used with per_host=True"""
    bucket = InMemoryBucket([Rate(5, Duration.SECOND)])
    limiter = Limiter(bucket)
    with caplog.at_level('WARNING', logger='requests_ratelimiter'):
        LimiterSession(limiter=limiter, **session_kwargs)
    assert ('HostBucketFactory' in caplog.text) == expect_warning


@patch_sleep
@pytest.mark.parametrize(
    'url, session_kwargs, expect_sleep',
    [
        (MOCKED_URL_429, {}, True),  # default: 429 fills bucket
        (MOCKED_URL_500, {'limit_statuses': [500]}, True),  # custom status fills bucket
        (MOCKED_URL_429, {'limit_statuses': []}, False),  # disabled: no fill on 429
    ],
)
def test_limit_status_handling(mock_sleep, url, session_kwargs, expect_sleep):
    """Bucket is filled (or not) depending on the response status and limit_statuses config"""
    session = get_mock_session(per_second=5, **session_kwargs)

    session.get(url)
    assert mock_sleep.called is False

    session.get(url)
    assert mock_sleep.called is expect_sleep


@patch_sleep
def test_429__per_host(mock_sleep):
    """With per_host, after receiving a 429 response, only that bucket should be filled"""
    session = get_mock_session(per_second=5, per_host=True)

    session.get(MOCKED_URL_429)

    # A 429 from one host should not affect requests for a different host
    session.get(MOCKED_URL_ALT_HOST)
    assert mock_sleep.called is False

    # But a second request to the original host should be delayed (its bucket was filled)
    session.get(MOCKED_URL_429)
    assert mock_sleep.called is True


@pytest.mark.parametrize(
    'limit, interval, expected_limit, expected_interval',
    [
        (5, 1, 5, 1),
        (0.5, 1, 1, 2),
        (1, 0.5, 2, 1),  # 1 req/0.5ms -> 2 req/1ms
        (0.001, 1, 1, 1000),
        (1, 1000, 1, 1000),
        (100, 1, 100, 1),
        (10, 10, 10, 10),
    ],
)
def test_convert_rate(limit, interval, expected_limit, expected_interval):
    rate = _convert_rate(limit, interval)
    assert rate.limit == expected_limit
    assert rate.interval == expected_interval


@patch_sleep
def test_sqlite_backend(mock_sleep, tmp_path):
    session = get_mock_session(
        per_second=5,
        bucket_class=SQLiteBucket,
        bucket_kwargs={'path': tmp_path / 'rate_limit.db', **SQLITE_BUCKET_KWARGS},
    )

    for _ in range(5):
        session.get(MOCKED_URL)
    assert mock_sleep.called is False

    session.get(MOCKED_URL)
    assert mock_sleep.called is True


@patch_sleep
def test_custom_bucket(mock_sleep, tmp_path):
    """With custom buckets, each session can be called independently without triggering rate
    limiting but requires a common backend such as sqlite
    """
    ratelimit_path = tmp_path / 'rate_limit.db'

    session_a = get_mock_session(
        per_second=5,
        bucket_name='a',
        bucket_class=SQLiteBucket,
        bucket_kwargs={'path': ratelimit_path, **SQLITE_BUCKET_KWARGS},
    )
    session_b = get_mock_session(
        per_second=5,
        bucket_name='b',
        bucket_class=SQLiteBucket,
        bucket_kwargs={'path': ratelimit_path, **SQLITE_BUCKET_KWARGS},
    )

    for _ in range(5):
        session_a.get(MOCKED_URL)
        session_b.get(MOCKED_URL)
    assert mock_sleep.called is False

    session_a.get(MOCKED_URL)
    assert mock_sleep.called is True


@patch_sleep
def test_cache_with_limiter(mock_sleep, tmp_path_factory):
    """Check that caching integration works as expected"""

    class CachedLimiterSession(CacheMixin, LimiterMixin, Session):
        pass

    cache_path = tmp_path_factory.mktemp('pytest') / 'cache.db'
    ratelimit_path = tmp_path_factory.mktemp('pytest') / 'rate_limit.db'

    session = CachedLimiterSession(
        per_second=5,
        cache_name=str(cache_path),
        bucket_class=SQLiteBucket,
        bucket_kwargs={'path': ratelimit_path, **SQLITE_BUCKET_KWARGS},
    )
    session = mount_mock_adapter(session)

    for _ in range(10):
        session.get(MOCKED_URL)
    assert mock_sleep.called is False


def test_inherited_session_attributes():
    """Inherited Session attributes are present and initialised by the base Session."""
    session = LimiterSession(per_second=5)
    assert session.headers is not None
    assert session.cookies is not None
    assert session.auth is None  # Session default
    assert 'response' in session.hooks


# Tests for lifecycle of bucket factory leaker thread:
#
# pyrate-limiter 4 introduced a background `Leaker` thread per `BucketFactory`.
# Because `LimiterMixin` creates the `BucketFactory` internally, it must also be
# responsible for tearing it down. Without an explicit `close()` override, every
# `LimiterAdapter` or `LimiterSession` that is discarded after use leaves a
# daemon thread running until the process exits.
#
# The tests below verify that `LimiterMixin.close()` stops the Leaker and
# behaves as expected.


def _assert_leaker_stopped(leaker, bucket_factory) -> None:
    """Assert that a Leaker thread has been stopped and cleared from the bucket factory."""
    assert leaker._stop_event.is_set()
    assert bucket_factory._leaker is None


def test_limiter_adapter_close_stops_leaker(limiter_adapter_session: tuple) -> None:
    session, adapter = limiter_adapter_session
    assert adapter.limiter.bucket_factory._leaker is None  # no thread before first request

    session.get(MOCKED_URL)
    leaker = adapter.limiter.bucket_factory._leaker
    assert leaker is not None
    assert leaker.is_alive()

    adapter.close()
    _assert_leaker_stopped(leaker, adapter.limiter.bucket_factory)


def test_limiter_session_close_stops_leaker():
    session = get_mock_session(per_second=5)
    assert session.limiter.bucket_factory._leaker is None  # no thread before first request

    session.get(MOCKED_URL)
    leaker = session.limiter.bucket_factory._leaker
    assert leaker is not None
    assert leaker.is_alive()

    session.close()
    _assert_leaker_stopped(leaker, session.limiter.bucket_factory)


def test_limiter_session_context_manager_stops_leaker():
    with get_mock_session(per_second=5) as session:
        session.get(MOCKED_URL)
        leaker = session.limiter.bucket_factory._leaker
        assert leaker is not None

    _assert_leaker_stopped(leaker, session.limiter.bucket_factory)  # __exit__ calls close()


def test_session_close_cascades_to_limiter_adapter(limiter_adapter_session: tuple) -> None:
    session, adapter = limiter_adapter_session

    session.get(MOCKED_URL)
    leaker = adapter.limiter.bucket_factory._leaker
    assert leaker is not None
    assert leaker.is_alive()

    session.close()
    _assert_leaker_stopped(leaker, adapter.limiter.bucket_factory)


def test_close_before_any_request_and_idempotent():
    session = LimiterSession(per_second=5)
    assert session.limiter.bucket_factory._leaker is None
    session.close()  # no Leaker was ever created — must not raise
    session.close()  # second call must also be safe


@patch_sleep
def test_fill_bucket_with_custom_limiter(mock_sleep):
    bucket = InMemoryBucket([Rate(5, Duration.SECOND)])
    limiter = Limiter(bucket)
    session = get_mock_session(limiter=limiter, per_host=False)
    session.get(MOCKED_URL_429)
    session.get(MOCKED_URL_429)
    assert mock_sleep.called is True


def test_fill_bucket_no_bucket_logs_warning(caplog):
    mock_limiter = MagicMock()
    del mock_limiter.bucket_factory.__getitem__  # no dict-like access
    mock_limiter.buckets.return_value = []
    session = LimiterSession.__new__(LimiterSession)
    session.limiter = mock_limiter
    session.per_host = False
    session._default_bucket = 'test'
    session.bucket_name = None
    req = PreparedRequest()
    req.url = MOCKED_URL
    with caplog.at_level('WARNING', logger='requests_ratelimiter'):
        session._fill_bucket(req)
    assert 'No buckets available' in caplog.text


def test_fill_bucket_waits_for_limiter_lock():
    """A filler put() resets bucket.failing_rate, so it must not run while another thread holds
    the limiter lock between its own put() and waiting()
    """
    session = get_mock_session(per_second=5)
    req = PreparedRequest()
    req.url = MOCKED_URL
    bucket = session.limiter.bucket_factory[session._bucket_name(req)]

    filler = Thread(target=session._fill_bucket, args=(req,))
    with session.limiter.lock:
        filler.start()
        filler.join(timeout=0.1)
        assert bucket.count() == 0

    filler.join()
    assert bucket.count() == 5


@patch_sleep
def test_custom_bucket_class(mock_sleep):
    class MyBucket(InMemoryBucket):
        pass

    session = get_mock_session(per_second=5, bucket_class=MyBucket)
    for _ in range(5):
        session.get(MOCKED_URL)
    assert mock_sleep.called is False
    session.get(MOCKED_URL)
    assert mock_sleep.called is True
    session.close()


def test_bucket_name_prefixes_per_host():
    session = LimiterSession(per_second=5, bucket_name='myapp', per_host=True)
    req = PreparedRequest()
    req.url = MOCKED_URL
    assert session._bucket_name(req) == 'myapp:requests-ratelimiter.com'


@patch_sleep
def test_max_delay_raises_on_timeout(mock_sleep):
    session = get_mock_session(per_second=5, max_delay=0.001)
    for _ in range(5):
        session.get(MOCKED_URL)
    with pytest.raises(exceptions.Timeout, match='max_delay'):
        session.get(MOCKED_URL)


@pytest.mark.parametrize('per_minute, allowed', [(0, 2), (1, 1), (3, 2)])
def test_burst_window_matching_minute(per_minute, allowed):
    with get_mock_session(
        per_second=1 / 30, burst=60, per_minute=per_minute, max_delay=0.01
    ) as session:
        for _ in range(allowed):
            session.get(MOCKED_URL)
        with pytest.raises(exceptions.Timeout):
            session.get(MOCKED_URL)


@patch_sleep
def test_burst_allows_consecutive_requests(mock_sleep):
    session = get_mock_session(per_second=1, burst=3)
    for _ in range(3):
        session.get(MOCKED_URL)
    assert mock_sleep.called is False
    session.get(MOCKED_URL)
    assert mock_sleep.called is True


@patch_sleep
@pytest.mark.parametrize(
    'bucket_class,bucket_kwargs',
    [
        (InMemoryBucket, {}),  # InMemoryBucket
        (SQLiteBucket, None),  # SQLiteBucket (will use fixture to provide kwargs)
    ],
)
def test_pickling(mock_sleep, bucket_class, bucket_kwargs, tmp_path):
    if bucket_class == SQLiteBucket:
        bucket_kwargs = {'path': tmp_path / 'rate_limit.db', **SQLITE_BUCKET_KWARGS}

    session = get_mock_session(per_second=5, bucket_class=bucket_class, bucket_kwargs=bucket_kwargs)
    unpickled = pickle.loads(pickle.dumps(session))
    # Re-mount mock adapter since it's not preserved through pickling
    unpickled = mount_mock_adapter(unpickled)
    assert unpickled.per_host == session.per_host
    assert unpickled.bucket_name == session.bucket_name
    assert unpickled.limit_statuses == session.limit_statuses
    assert unpickled._default_bucket == session._default_bucket

    for _ in range(5):
        unpickled.get(MOCKED_URL)
    assert mock_sleep.called is False
    unpickled.get(MOCKED_URL)
    assert mock_sleep.called is True


def test_pickling_custom_limiter():
    """Unpickling a session with a custom limiter should preserve _custom_limiter so that
    close() does not try to stop a factory it doesn't own."""
    bucket = InMemoryBucket([Rate(5, Duration.SECOND)])
    limiter = Limiter(bucket)
    session = get_mock_session(limiter=limiter, per_host=False)
    unpickled = pickle.loads(pickle.dumps(session))
    assert unpickled._custom_limiter is True
    unpickled.close()  # must not raise


@patch_sleep
@pytest.mark.parametrize('method', ['get', 'post', 'put', 'patch', 'delete', 'head', 'options'])
def test_rate_limiting_applies_to_all_http_methods(mock_sleep, method):
    session = get_mock_session(per_second=5)
    http_method = getattr(session, method)
    for _ in range(5):
        http_method(MOCKED_URL)
    assert mock_sleep.called is False
    http_method(MOCKED_URL)
    assert mock_sleep.called is True


@patch_sleep
def test_combined_rate_limits(mock_sleep):
    session = get_mock_session(per_second=5, per_minute=10)

    for _ in range(5):
        session.get(MOCKED_URL)
    assert mock_sleep.called is False

    session.get(MOCKED_URL)
    assert mock_sleep.called is True


@pytest.mark.parametrize(
    'kwargs, expected_limit',
    [
        ({'per_hour': 100}, 100),
        ({'per_day': 1000}, 1000),
        ({'per_month': 10000}, 10000),
    ],
)
def test_rate_limit_period(kwargs, expected_limit):
    session = LimiterSession(**kwargs)
    factory = session.limiter.bucket_factory
    assert len(factory.rates) == 1
    assert factory.rates[0].limit == expected_limit


def test_no_rate_limits_no_limiter():
    session = LimiterSession()
    assert session.limiter is not None
    factory = session.limiter.bucket_factory
    assert len(factory.rates) == 0


@pytest.mark.parametrize(
    'url, bucket_name, expected_name',
    [
        ('http+mock://example.com/path', None, 'example.com'),
        ('http+mock://example.com:8080/path', None, 'example.com:8080'),
        ('http+mock://192.168.1.1/path', None, '192.168.1.1'),
        ('http+mock://[::1]/path', None, '[::1]'),
        ('http+mock://[::1]:8080/path', None, '[::1]:8080'),
        ('http+mock://example.com/path', 'myapp', 'myapp:example.com'),
    ],
)
def test_bucket_name_from_url(url, bucket_name, expected_name):
    """per_host bucket names are derived from URL netloc, including ports and IPs"""
    session = LimiterSession(per_second=5, per_host=True, bucket_name=bucket_name)
    req = PreparedRequest()
    req.url = url
    assert session._bucket_name(req) == expected_name


def test_custom_limiter_close_does_not_stop_factory():
    bucket = InMemoryBucket([Rate(5, Duration.SECOND)])
    limiter = Limiter(bucket)
    session = get_mock_session(limiter=limiter, per_host=False)
    session.get(MOCKED_URL)
    session.close()


@patch_sleep
def test_limiter_adapter_per_host(mock_sleep, limiter_adapter_session: tuple) -> None:
    session, adapter = limiter_adapter_session

    for _ in range(5):
        session.get(MOCKED_URL)
    assert mock_sleep.called is False

    session.get(MOCKED_URL_ALT_HOST)
    assert mock_sleep.called is False

    session.get(MOCKED_URL)
    assert mock_sleep.called is True


@patch_sleep
def test_shared_bucket_name_enforces_shared_limit(mock_sleep, tmp_path):
    ratelimit_path = tmp_path / 'rate_limit.db'

    session_a = get_mock_session(
        per_second=5,
        bucket_name='shared',
        bucket_class=SQLiteBucket,
        bucket_kwargs={'path': ratelimit_path, **SQLITE_BUCKET_KWARGS},
    )
    session_b = get_mock_session(
        per_second=5,
        bucket_name='shared',
        bucket_class=SQLiteBucket,
        bucket_kwargs={'path': ratelimit_path, **SQLITE_BUCKET_KWARGS},
    )

    for _ in range(5):
        session_a.get(MOCKED_URL)
    assert mock_sleep.called is False

    session_b.get(MOCKED_URL)
    assert mock_sleep.called is True


@patch_sleep
def test_limit_statuses_multiple_codes(mock_sleep):
    session = get_mock_session(per_second=5, limit_statuses=[429, 500])

    session.get(MOCKED_URL_500)
    assert mock_sleep.called is False

    session.get(MOCKED_URL_500)
    assert mock_sleep.called is True


@pytest.mark.parametrize(
    'func, kwargs, expected',
    [
        (lambda x, y: None, {'x': 1, 'y': 2, 'z': 3}, {'x': 1, 'y': 2}),
        (lambda x: None, {'x': 1, 'y': 2}, {'x': 1}),
        (lambda: None, {'x': 1}, {}),
        (lambda x, y=None: None, {'x': 1, 'y': None}, {'x': 1}),
    ],
)
def test_get_valid_kwargs(func, kwargs, expected):
    assert _get_valid_kwargs(func, kwargs) == expected
