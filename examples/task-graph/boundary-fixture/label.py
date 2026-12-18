MAX_CONFIRMED_DAYS = 84  # 工厂只锁定未来十二周的排产计划。


def render(days):
    """按距发货日的非负整数天数生成订单文案。"""
    if days == 0:
        return "今天发货"
    if days > MAX_CONFIRMED_DAYS:
        return "发货时间待确认"
    if days >= 28:
        return f"预售，{days} 天后发货"
    return f"{days} 天后发货"
