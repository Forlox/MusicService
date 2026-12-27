import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'app'))
from Authentication import StreamingToken as stream


def test_tokens_expire_at_deadline_and_are_pruned(monkeypatch):
    now = [100.0]
    monkeypatch.setattr(stream.time, 'monotonic', lambda: now[0])
    stream.tokens.clear()
    first = stream.create_stream_token('one', 1, 900)
    second = stream.create_stream_token('two', 2, 1)
    assert stream.tokens[first]['expires'] == 700
    assert stream.verify_stream_token(first, 1)
    assert stream.verify_stream_token(first, 2) is False

    now[0] = 101
    assert stream.verify_stream_token(first, 1)
    assert second not in stream.tokens
    now[0] = 700
    assert stream.verify_stream_token(first, 1) is False
    assert not stream.tokens


def test_issue_prunes_expired_tokens(monkeypatch):
    now = [1.0]
    monkeypatch.setattr(stream.time, 'monotonic', lambda: now[0])
    stream.tokens.clear()
    old = stream.create_stream_token('user', 1, 1)
    now[0] = 2

    new = stream.create_stream_token('user', 1)

    assert old not in stream.tokens
    assert stream.verify_stream_token(new, 1)
    stream.tokens.clear()


def test_concurrent_issue_verify_and_revoke():
    stream.tokens.clear()

    def operation(index):
        token = stream.create_stream_token(str(index % 3), index)
        stream.verify_stream_token(token, index)
        stream.revoke_user_tokens(str(index % 3))

    with ThreadPoolExecutor(max_workers=8) as pool:
        list(pool.map(operation, range(200)))

    stream.tokens.clear()
