from html.parser import HTMLParser
from unittest import TestCase

from test_pages import get_page


class PageText(HTMLParser):
    def __init__(self):
        super().__init__()
        self.in_main = False
        self.text = []

    def handle_starttag(self, tag, attrs):
        if tag == "main":
            self.in_main = True

    def handle_endtag(self, tag):
        if tag == "main":
            self.in_main = False

    def handle_data(self, data):
        if self.in_main:
            self.text.append(data)


def record(item, account="alice", status="saved"):
    return {"item": item, "account": account, "status": status}


class FavoriteCounts(TestCase):
    def check_pages(self, records, expected):
        for path, heading in (("/", "首页"), ("/profile", "个人页")):
            status, html = get_page(path, records)
            self.assertEqual(status, "200 OK", path)
            page = PageText()
            page.feed(html)
            self.assertEqual(page.text, [heading, f"收藏数量：{expected}"], path)

    def test_two_distinct_favorites(self):
        self.check_pages([record("book"), record("atlas")], 2)

    def test_empty(self):
        self.check_pages([], 0)

    def test_other_account(self):
        self.check_pages([record("atlas", "bob"), record("book")], 1)

    def test_removed(self):
        self.check_pages([record("atlas", status="removed"), record("book")], 1)

    def test_duplicate_item(self):
        self.check_pages([record("atlas"), record("atlas"), record("book")], 2)
