import io
import unittest
from fastapi.testclient import TestClient

from web.server import app


class WebServerTests(unittest.TestCase):
    def setUp(self):
        self.client = TestClient(app)

    def test_index_serves_html(self):
        res = self.client.get("/")
        self.assertEqual(res.status_code, 200)
        self.assertIn("Cinematix", res.text)
        self.assertIn("projects-drawer", res.text)

    def test_health_and_settings_endpoints(self):
        h = self.client.get("/api/health")
        self.assertEqual(h.status_code, 200)
        data = h.json()
        self.assertIn("ffmpeg", data)
        self.assertIn("has_pexels_key", data)

        s = self.client.get("/api/settings")
        self.assertEqual(s.status_code, 200)
        sdata = s.json()
        self.assertNotIn("pexels_api_key", sdata)
        self.assertIn("has_pexels_key", sdata)

    def test_projects_list_and_invalid_download_rejected(self):
        p = self.client.get("/api/projects")
        self.assertEqual(p.status_code, 200)
        self.assertIn("projects", p.json())

        bad = self.client.get("/api/projects/nonexistent/download/secret.env")
        self.assertEqual(bad.status_code, 400)

    def test_create_job_rejects_invalid_audio_extension(self):
        res = self.client.post(
            "/api/jobs",
            files={"audio": ("bad.exe", io.BytesIO(b"nope"), "application/octet-stream")},
        )
        self.assertEqual(res.status_code, 400)


if __name__ == "__main__":
    unittest.main()
