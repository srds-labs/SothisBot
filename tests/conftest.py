"""按需实例化合成卡库；不初始化 NoneBot、不读取真实配置。"""
pytest_plugins = ["support.catalog", "support.matchers"]
