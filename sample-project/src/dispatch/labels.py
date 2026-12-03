def shipping_label(days: int) -> str:
    """Format the number of working days until dispatch."""
    if days < 0:
        return "已过期"
    return f"{days} 天后"
