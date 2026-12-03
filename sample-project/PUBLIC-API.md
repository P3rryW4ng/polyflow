# 物流发货倒计时

调用方从 `dispatch.labels` 导入 `shipping_label(days: int) -> str`，传入距发货日的整数工作日数，得到用于界面显示的中文短语。

负数表示已过期，显示“已过期”。当前版本把非负整数显示为“{days} 天后”，数字与“天后”之间有一个空格。产品需求可以调整指定边界的显示用语。

源码包位于 `src`。测试使用 Python 标准库 `unittest`，测试目录为 `tests`。在项目根目录运行 `PYTHONPATH=src python3 -m unittest discover -s tests -v`。

调用方还依赖旧版本对布尔值和浮点数的显示。此兼容行为保留：False 显示“False 天后”，True 显示“True 天后”，0.0 显示“0.0 天后”，1.0 显示“1.0 天后”。这些输入不属于需求中的整数工作日。
