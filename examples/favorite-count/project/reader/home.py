def render_home(records, account):
    count = len({
        row["item"] for row in records
        if row["account"] == account and row["status"] == "saved"
    })
    return f"<h1>首页</h1><p>收藏数量：{count}</p>"
