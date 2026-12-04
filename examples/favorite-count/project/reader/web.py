from wsgiref.simple_server import make_server

from .home import render_home
from .profile import render_profile


def application(records, account):
    routes = {"/": render_home, "/profile": render_profile}
    navigation = '<nav><a href="/">首页</a> · <a href="/profile">个人页</a></nav>'

    def respond(environ, start_response):
        page = routes.get(environ["PATH_INFO"])
        status = "200 OK" if page else "404 Not Found"
        content = page(records, account) if page else "<h1>页面不存在</h1>"
        html = f'<!doctype html><html lang="zh"><meta charset="utf-8"><title>读书台</title>{navigation}<main>{content}</main></html>'
        start_response(status, [("Content-Type", "text/html; charset=utf-8")])
        return [html.encode("utf-8")]

    return respond


if __name__ == "__main__":
    records = [
        {"account": "demo", "item": "paperback", "status": "saved"},
        {"account": "demo", "item": "paperback", "status": "saved"},
        {"account": "demo", "item": "atlas", "status": "saved"},
    ]
    with make_server("127.0.0.1", 8080, application(records, "demo")) as server:
        print("http://127.0.0.1:8080", flush=True)
        server.serve_forever()
