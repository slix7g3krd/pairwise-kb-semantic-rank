# pairwise-kb-semantic-rank

## 领域

应用开发

## 主题

知识库语义检索排序

## 说明

排序按融合、旧版按生效、同源按聚合。针对企业知识库检索的六类线上缺陷，
`ai/kbrank.py` 实现了一条可组合的检索排序管线：

| 线上缺陷 | 修复手段 | 入口函数 |
| --- | --- | --- |
| 最相关制度排到第五页 | 字面/语义双路 RRF 相关度融合排序 | `kbr_hybrid_rank` |
| 结果含三个月前旧版 | 按生效/失效日期过滤，同系列只留现行版 | `kbr_effective_filter` |
| 高亮词与搜索词不一致 | 搜索词经同义词表扩展后最长匹配高亮 | `kbr_synonym_highlight` |
| 一篇文档十段占十条 | 分块命中按文档聚合，保留最佳分块 | `kbr_doc_aggregate` |
| 英文缩写搜不到中文文档 | 缩写按别名词表扩展为中文检索词 | `kbr_alias_dict` |
| 召回噪声多 | 融合分低于阈值截断 + 合规校验 | `kbr_hybrid_rank` / `validate_kbrank` |

## 目录

- `ai/__init__.py`
- `ai/kbrank.py`：15 个入口函数，含内置演示数据；传真实参数即处理真实数据，
  传 `1` 或 `None` 走演示场景（对齐测试契约）
- `tests/test_kbrank.py`：15 个参数化用例
- `conftest.py`：把仓库根目录加入 `sys.path`

## 函数清单

- 六项修复：`kbr_hybrid_rank`、`kbr_effective_filter`、`kbr_synonym_highlight`、
  `kbr_doc_aggregate`、`kbr_alias_dict`、`kbr_score_explain`
- 管线配套：`load_kbrank`（装载数据包）、`build_kbrank`（构建现行版索引与别名覆盖）、
  `render_kbrank`（渲染结果）、`validate_kbrank`（阈值/版本/去重校验）、
  `metrics_kbrank`（P@10、Recall、MRR、nDCG、旧版率、重复率对比）
- 运维能力：`audit_kbrank`（审计留痕，含输出哈希）、`fallback_kbrank`（零结果兜底）、
  `determinism_kbrank`（确定性校验）、`replay_kbrank`（按审计记录回放）

## 运行

```bash
python -m pytest -q
```

仅依赖标准库；所有输出为可 JSON 序列化的基础类型，保证可回放、可比较。
