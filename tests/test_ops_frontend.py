import os
import unittest
from unittest.mock import patch

from ops_frontend.ops_frontend.ops_frontend import _api_url


class OpsFrontendConfigTests(unittest.TestCase):
    def test_api_url_requires_https_outside_local_development(self):
        with patch.dict(os.environ, {"DELLIVERY_API_URL": "http://api.example.test"}):
            with self.assertRaises(RuntimeError):
                _api_url()

    def test_api_url_allows_local_http_for_development(self):
        with patch.dict(os.environ, {"DELLIVERY_API_URL": "http://localhost:8000/"}):
            self.assertEqual(_api_url(), "http://localhost:8000")


if __name__ == "__main__":
    unittest.main()
