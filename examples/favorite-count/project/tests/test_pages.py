from unittest import TestCase
from wsgiref.util import setup_testing_defaults

from reader.web import application


def get_page(path, records=(), account="alice"):
    environ = {}
    setup_testing_defaults(environ)
    environ["PATH_INFO"] = path
    response = {}

    def start_response(status, headers):
        response["status"] = status

    html = b"".join(application(records, account)(environ, start_response)).decode("utf-8")
    return response["status"], html


class PageRoutes(TestCase):
    def test_navigation(self):
        for path, heading in (("/", "首页"), ("/profile", "个人页")):
            status, html = get_page(path)
            self.assertEqual(status, "200 OK")
            self.assertIn(f"<h1>{heading}</h1>", html)
            self.assertIn('href="/"', html)
            self.assertIn('href="/profile"', html)

    def test_missing_page(self):
        status, _ = get_page("/missing")
        self.assertEqual(status, "404 Not Found")
