import http.client
import json
import os
import tempfile
import threading
import unittest
from unittest import mock

import server


class Test(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        patch = mock.patch.object(server, "CONFIG_FILE", os.path.join(folder.name, "config.json"))
        patch.start()
        self.addCleanup(patch.stop)
        self.httpd = server.ReusableThreadingHTTPServer(("127.0.0.1", 0), server.RequestHandler)
        self.addCleanup(self.httpd.server_close)
        self.addCleanup(self.httpd.shutdown)
        threading.Thread(target=self.httpd.serve_forever, args=(0.05,), daemon=True).start()

    def request(self, method, path, body=None):
        conn = http.client.HTTPConnection("127.0.0.1", self.httpd.server_port, timeout=5)
        self.addCleanup(conn.close)
        conn.request(method, path, body and json.dumps(body))
        return conn.getresponse().read()

    def test_only_public_files_are_served(self):
        index = self.request("GET", "/")
        self.assertIn(b"Reddit Scouter", index)
        self.assertIn(b".band", self.request("GET", "/style.css?v=2"))
        self.assertIn(b".band", self.request("GET", "/public/style.css"))
        for path in ("/../server.py", "/..%2fserver.py", "/public/..%2fserver.py", "/public/../server.py",
                     "/..%5cserver.py", "/public/..%5cserver.py", "/%2e%2e/server.py",
                     "/" + server.BASE_DIR.replace("\\", "/") + "/server.py"):
            self.assertEqual(self.request("GET", path), index, path)

    def test_blank_secret_is_kept_until_the_client_id_is_cleared(self):
        def save(client_id, secret):
            self.request("POST", "/api/settings", {"client_id": client_id, "client_secret": secret, "user_agent": ""})
            return server.load_config()["client_secret"]

        self.assertEqual(save("id", "secret"), "secret")
        self.assertEqual(save("id", ""), "secret")
        self.assertEqual(save("", ""), "")

    def test_older_tells_the_end_of_a_history_from_a_failure(self):
        ask = "/api/older?username=bob&kind=comment&source=archive&before=1700000000"
        for answer, expected in [
            (({"data": []}, 200), {"items": []}),
            ((None, 500), {"error": "No answer"}),
            (({"data": [{"id": "a", "body": "hi"}]}, 200), None),
        ]:
            with mock.patch.object(server.RedditScraper, "fetch_url", return_value=answer) as fetch:
                reply = json.loads(self.request("GET", ask))
            self.assertIn("comment/?author=bob&size=100&before=1700000000", fetch.call_args[0][0])
            if expected:
                self.assertEqual(reply, expected)
            else:
                self.assertEqual(reply["items"][0]["body"], "hi")

    def test_older_rejects_odd_parameters(self):
        with mock.patch.object(server.RedditScraper, "fetch_url") as fetch:
            for bad in ("kind=comment&source=archive", "username=b&kind=x&source=archive", "username=b&kind=comment&source=x",
                        "username=b&kind=comment&source=archive&before=1%26size=9", "username=b&kind=comment&source=reddit&after=t1_a%26b"):
                self.assertEqual(json.loads(self.request("GET", "/api/older?" + bad)), {"error": "Bad request"}, bad)
            fetch.assert_not_called()


if __name__ == "__main__":
    unittest.main()
