def home_lines(saved_count: int, message_count: int) -> list[str]:
    """Return the visible home screen rows."""
    return [f"收藏: {saved_count}", f"消息: {message_count}"]
