# pairwise-kb-semantic-rank

## 领域

应用开发

## 主题

知识库语义检索排序

## 说明

排序按融合、旧版按生效、同源按聚合。

## 目录

- `ai/__init__.py`
- `ai/kbrank.py`：15 个待实现函数，当前全部抛出 `NotImplementedError`
- `tests/test_kbrank.py`：15 个参数化用例
- `conftest.py`：把仓库根目录加入 `sys.path`

## 运行

```bash
python -m pytest -q
```

初始状态：15 个用例全部失败。
