"""Local intent routing for evidence retrieval. Never generates facts."""

import re
from collections import Counter
from functools import lru_cache
from math import log

EXAMPLES = {
    "sector_member": ("主营归类", "产业归属", "业务分类", "属于什么产业", "经营领域", "所属领域"),
    "supplies": ("供货对象", "下游客户", "向谁供货", "产品卖给谁", "销往哪里", "客户名单"),
    "buys_from": ("上游厂商", "原料来源", "向谁进货", "从哪里买", "买入原料", "进货渠道"),
    "competes_with": ("同行对手", "竞品有哪些", "同业对手", "对标公司", "同业比较", "主要对手"),
    "event_link": ("近期公告", "最新消息", "公司新闻", "重大事项", "披露了什么", "近期动态"),
    "trend": ("价格走势", "行情方向", "涨跌方向", "近期表现", "价格动向", "股价变化"),
    "exposed_to": ("风险暴露", "受哪些因素影响", "关联商品", "敏感因素", "原材料风险", "商品关联"),
}


def _tokens(text):
    return [word[i : i + 2] for word in re.findall(r"[\u4e00-\u9fff]+", text) for i in range(len(word) - 1)]


@lru_cache(maxsize=1)
def _fit():
    counts = {
        label: Counter(token for row in examples for token in _tokens(row)) for label, examples in EXAMPLES.items()
    }
    return counts, set().union(*counts.values())


def classify(text):
    counts, vocab = _fit()
    words = set(_tokens(text)) & vocab
    if len(words) < 2:
        return None
    ranked = sorted(
        (
            (sum(log((table[word] + 1) / (table.total() + len(vocab))) for word in sorted(words)), label)
            for label, table in counts.items()
        ),
        reverse=True,
    )
    best, label = ranked[0]
    if best - ranked[1][0] < 1 or len(words & counts[label].keys()) < 2:
        return None
    return label
