"""Public build must not expose the excluded mail integration."""
import http.client
import json
import threading

from jobclaw.extension_bridge import create_server
from tests.test_extension_bridge import bridge


def test_mail_endpoints_are_absent(bridge):
    server = create_server(bridge, 0)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        for method, path in [('GET', '/email'), ('POST', '/email/send'), ('POST', '/email/connect')]:
            conn = http.client.HTTPConnection('127.0.0.1', server.server_port, timeout=5)
            conn.request(method, path, None if method == 'GET' else json.dumps({}),
                         {'Authorization': 'Bearer ' + bridge.token, 'Content-Type': 'application/json'})
            response = conn.getresponse()
            assert response.status == 404
            response.read()
            conn.close()
    finally:
        server.shutdown()
        server.server_close()
        thread.join()
