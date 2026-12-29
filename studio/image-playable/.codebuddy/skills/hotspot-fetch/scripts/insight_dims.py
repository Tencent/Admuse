"""热点链路的共享常量：六维画像、形态、方案角色枚举。

单独抽出来是为了让 ``insight_schema`` / ``insight_matching`` / ``hotspot_insight``
都引用同一份定义，避免「同名字段在两处枚举不一致」这类难查的契约漂移。
"""
from __future__ import annotations

#: 热点六维意图（与 DR tools_hotspot.DIMS 完全一致，顺序也一致——
#: 前端雷达图按索引画轴，顺序变了图形会错位）
DIMS = ("目标人群", "情绪心理触发", "场景", "卖点", "节点类型", "商品机会")

#: 支持的画幅
FORMS = (2277, 311, 711, 712)

#: 方案里各槽位的叙事角色（与 DR insight_schema.ROLES 一致）
ROLES = ("hook", "subject", "product", "scene", "contrast", "detail", "cta")

#: 商品与热点的结合方式
PRODUCT_ROLES = ("solves_need", "completes_style", "enables_scene",
                 "symbolic_gift", "other")

#: 画面主体类型
SUBJECTS = ("person_wearing", "product_closeup", "scene", "mixed", "unknown")

#: 文案密度
TEXT_DENSITY = ("low", "medium", "high", "unknown")

#: 单图 / 九图 / 皆可
MODES = ("single", "grid", "any")

#: 机制类型（传播学分类，见 communication_theory.THEORIES）
MECHANISMS = ("attention_trigger", "contrast", "emotion", "discussion_motive",
              "utility", "aesthetic", "remix", "other")

#: 推论的确定性
UNCERTAINTY = ("low", "medium", "high")

#: 方案可执行度
BRIEF_STATUS = ("executable", "needs_review", "not_executable")

#: 解析整体状态
INSIGHT_STATUS = ("ready", "partial", "insufficient_evidence", "needs_review", "analyzed")
