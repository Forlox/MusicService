import logging
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'app'))
from logging_config import AccessLogFilter


def test_access_log_omits_query_secrets():
    record = logging.LogRecord('uvicorn.access', logging.INFO, '', 0, '%s - "%s %s HTTP/%s" %d',
                               ('127.0.0.1', 'GET', '/stream/play/1?token=secret', '1.1', 200), None)

    assert AccessLogFilter().filter(record)
    assert 'secret' not in record.getMessage()
    assert '/stream/play/1' in record.getMessage()
