"""Keep each review on its recorded 100-point scale, including pre-seam reviews."""

import math

from common import require

VERSION = "seams-15-v2"
GROUPS = (4, 4, 4, 3, 2, 3)
LEGACY_VERSION = "evidence-20-v1"
LEGACY_GROUPS = (5, 5, 4, 3, 3)
GROUPS_BY_VERSION = {VERSION: GROUPS, LEGACY_VERSION: LEGACY_GROUPS}

GUIDE = """独立逐项看片。不要估总分、看产量、按影片档次套分或把合格等同满分。每项单独按下列证据锚点给整数。
5 有直接证据充分满足该项，具有明确效果，该项找不到实质短板。4 功能成立但无突出表现，或存在可定位的轻微瑕疵。3 勉强成立或流于泛泛，有明显改进空间。2 明显损害理解或观看。1 基本失败。0 缺失或与证据相反。未能验证的关键事实不得猜测，标记不通过。按证据对每项独立判断，避免对同一瑕疵无依据重复扣分。抽帧间隔不代表真实停顿。审美偏好、假设收益不是既成缺陷。导致硬性退回的错误应落到具体小项，事实相反给该小项 0 分，不可把明确的错误仅当作轻微瑕疵。
只评前五组，按顺序给出 checks 五组，分别有 4、4、4、3、2 项。第六组衔接自然度由逐个拼接点的独立审核给出，动作与时空、对白字幕完整性、声音与节奏各5分。此处不要输出第六组，发现具体问题仍须指出。
1 首几秒人物行动清楚且第一处反应抓人、核心冲突具体、代价可感、30秒内主线接住问题。
2 动机有铺垫、因果和人物关系清楚、情节升级带来新信息且停顿和推进有节奏、至少一次有力的阶段回报。
3 结尾与主线相扣、逼到具体选择或真相、在完整语句与动作的恰当节点断开、答案未泄且继续观看有价值。先忽略尾卡，只看末场能否指出最后的触发动作、谁现在面临什么选择或真相以及答案是否出现。仅有全剧尚未解决的矛盾而末场情绪已收束，第二项最多3。重复介绍旧问题、泛泛预告或仅靠尾卡新造悬念，第四项最多3。给5要有具体的临界动作并在证据中指出。
4 目标语与事实准确、文字可读且避开重点、追剧提示清楚并对应正确剧名。
5 画面流畅无异常、原声清楚且音画吻合。
evidence 给五项，逐组用成片秒数 t 和具体可见或可听事实 fact 支撑亮点及所有扣分。叙事举开头30秒后且离结尾至少60秒的正文中段事件，悬念举末场的事。fix 写出最值得修复的实际剪点和保留的必要反应；没有实质瑕疵可写一条可选优化。安全、误导、关键断句、因果断裂、技术告警等硬性退回条件独立生效，不能被其他分项抵消。"""


def totals(mark, duration):
    scheme = mark.get("scheme")
    require(isinstance(scheme, str) and scheme in GROUPS_BY_VERSION, "unknown review scheme")
    counts = GROUPS_BY_VERSION[scheme]
    groups, facts = mark.get("checks"), mark.get("evidence")
    require(isinstance(groups, list) and len(groups) == len(counts), "missing review checks")
    require(isinstance(facts, list) and len(facts) == len(counts), "missing review facts")
    sums = []
    seen = set()
    for group, count, ev in zip(groups, counts, facts):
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


def weak_points(mark):
    """A closing card cannot compensate for an absent turning point in the film."""
    if mark.get("scheme") not in GROUPS_BY_VERSION:
        return []
    checks = mark["checks"]
    essential = (
        (0, 1, "让第一场动作交代具体冲突"),
        (0, -1, "让前30秒直接承接主线问题"),
        (1, 1, "补回动机、行动与人物关系之间缺少的因果"),
        (2, 1, "移动片尾剪点，保留让当事人立即面临选择或真相的具体事件"),
        (2, 3, "改在观众想马上看到的答案揭晓之前断开，保留必要的真实反应"),
    )
    return [msg for i, j, msg in essential if checks[i][j] < 4]


def meets_standard(mark, duration):
    require(totals(mark, duration) == mark.get("rubric"), "grade mismatch")
    counts = GROUPS_BY_VERSION[mark["scheme"]]
    return (
        mark["evidence"][0]["t"] <= 30
        and 30 <= mark["evidence"][1]["t"] <= duration - 60
        and not weak_points(mark)
        and mark["evidence"][2]["t"] >= duration - 60
        and all(s >= 4 * n for s, n in zip(mark["rubric"], counts))
        and all(min(group) >= 3 for group in mark["checks"])
    )
