import os
import unittest
from unittest.mock import AsyncMock, Mock, patch

from ops_frontend.ops_frontend.ops_frontend import OpsState, _api_url


class OpsFrontendConfigTests(unittest.TestCase):
    def test_api_url_requires_https_outside_local_development(self):
        with patch.dict(os.environ, {"DELLIVERY_API_URL": "http://api.example.test"}):
            with self.assertRaises(RuntimeError):
                _api_url()

    def test_api_url_allows_local_http_for_development(self):
        with patch.dict(os.environ, {"DELLIVERY_API_URL": "http://localhost:8000/"}):
            self.assertEqual(_api_url(), "http://localhost:8000")


class OpsFrontendRequestTests(unittest.IsolatedAsyncioTestCase):
    async def test_operations_requests_allow_time_for_database_resume(self):
        client = AsyncMock()
        client.__aenter__.return_value = client
        response = Mock(status_code=200)
        response.json.return_value = {}
        client.request.return_value = response

        with (
            patch(
                "ops_frontend.ops_frontend.ops_frontend._api_url",
                return_value="https://api.example.test",
            ),
            patch(
                "ops_frontend.ops_frontend.ops_frontend._ops_credentials",
                return_value=("pilot-ops", "test-password"),
            ),
            patch(
                "ops_frontend.ops_frontend.ops_frontend.httpx.AsyncClient",
                return_value=client,
            ) as client_factory,
        ):
            payload = await OpsState._request(
                object.__new__(OpsState), "GET", "/ops/metrics"
            )

        timeout = client_factory.call_args.kwargs["timeout"]
        self.assertEqual(payload, {})
        self.assertEqual(timeout.read, 120.0)
        self.assertEqual(timeout.connect, 10.0)


if __name__ == "__main__":
    unittest.main()
