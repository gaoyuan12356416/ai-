"""Criterion-level evidence for the five original dimensions. Never rescale or round."""

import math

from common import require

VERSION = "evidence-20-v1"
GROUPS = (5, 5, 4, 3, 3)

GUIDE = """独立逐项看片。不要估总分、看产量、按影片档次套分或把合格等同满分。每项单独按下列证据锚点给整数。
5 有直接证据充分满足该项，具有明确效果，该项找不到实质短板。4 功能成立但无突出表现，或存在可定位的轻微瑕疵。3 勉强成立或流于泛泛，有明显改进空间。2 明显损害理解或观看。1 基本失败。0 缺失或与证据相反。未能验证的关键事实不得猜测，标记不通过。按证据对每项独立判断，避免对同一瑕疵无依据重复扣分。抽帧间隔不代表真实停顿。审美偏好、假设收益不是既成缺陷。导致硬性退回的错误应落到具体小项，事实相反给该小项 0 分，不可把明确的错误仅当作轻微瑕疵。
按顺序给出 checks 五组，五组分别有 5、5、4、3、3 项。
1 首几秒人物行动可认、核心冲突具体、代价可感、第一处反应抓人、30秒内主线接住问题。
2 动机有铺垫、因果和人物关系清楚、升级有新信息而非反复、停顿和动作推进有节奏、至少一次有力的阶段回报。
3 结尾与主线相扣、逼到具体选择或真相、在完整语句与动作的恰当节点断开、答案未泄且继续观看有价值。
4 目标语与事实准确、文字可读且避开重点、追剧提示清楚并对应正确剧名。
5 画面流畅无异常、原声清楚且音画吻合、转场和接缝自然。
evidence 给五项，逐组用成片秒数 t 和具体可见或可听事实 fact 支撑亮点及所有扣分。叙事举正文中段的事，悬念举末场的事。fix 写出最值得修复的实际剪点和保留的必要反应；没有实质瑕疵可写一条可选优化。安全、误导、关键断句、因果断裂、技术告警等硬性退回条件独立生效，不能被其他分项抵消。"""


def totals(mark, duration):
    groups, facts = mark.get("checks"), mark.get("evidence")
    require(isinstance(groups, list) and len(groups) == 5, "missing review checks")
    require(isinstance(facts, list) and len(facts) == 5, "missing review facts")
    sums = []
    seen = set()
    for group, count, ev in zip(groups, GROUPS, facts):
        require(
            isinstance(group, list)
            and len(group) == count
            and all(type(x) is int and 0 <= x <= 5 for x in group),
            "invalid review checks",
        )
        require(isinstance(ev, dict), "bad evidence")
        t, fact = ev.get("t"), ev.get("fact")
        require(type(t) in (int, float) and math.isfinite(t) and 0 <= t <= duration, "evidence time")
        require(isinstance(fact, str) and len(fact.strip()) >= 6 and fact.strip() not in seen, "bad fact")
        seen.add(fact.strip())
        sums.append(sum(group))
    return sums


def meets_standard(mark, duration):
    require(mark.get("scheme") == VERSION and totals(mark, duration) == mark["rubric"], "grade mismatch")
    return (
        mark["evidence"][0]["t"] <= 30
        and mark["evidence"][2]["t"] >= duration - 60
        and all(s >= 4 * n for s, n in zip(mark["rubric"], GROUPS))
        and all(min(group) >= 3 for group in mark["checks"])
    )
