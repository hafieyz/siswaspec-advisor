import logging
import subprocess
import sys
import textwrap

import advisor.app  # noqa: F401  (importing the app installs the filter)


def access_record(client='203.0.113.8:51234'):
    # The shape uvicorn's access logger uses: (client_addr, method, path, http_version, status).
    return logging.LogRecord('uvicorn.access', logging.INFO, __file__, 1,
                             '%s - "%s %s HTTP/%s" %d', (client, 'GET', '/health', '1.1', 200), None)


def test_access_log_keeps_the_request_but_not_the_visitor_ip():
    record = access_record()
    for f in logging.getLogger('uvicorn.access').filters:
        f.filter(record)
    msg = record.getMessage()
    assert '203.0.113.8' not in msg
    assert '"GET /health HTTP/1.1" 200' in msg


def test_uvicorn_access_lines_have_no_ip_when_served():
    # Real uvicorn logging config, then the app module import (as `uvicorn advisor.app:app` does).
    script = textwrap.dedent('''
        import logging, logging.config
        from uvicorn.config import LOGGING_CONFIG
        logging.config.dictConfig(LOGGING_CONFIG)
        import advisor.app
        logging.getLogger('uvicorn.access').info('%s - "%s %s HTTP/%s" %d', '198.51.100.7:4000', 'POST', '/event', '1.1', 204)
    ''')
    out = subprocess.run([sys.executable, '-c', script], capture_output=True, text=True, check=True)
    lines = out.stdout + out.stderr
    assert '"POST /event HTTP/1.1" 204' in lines
    assert '198.51.100.7' not in lines
