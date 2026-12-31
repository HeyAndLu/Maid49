"""红藤牌局已核实的持续效果。只计已经生效的出牌，不让试算、反复读屏或幂等恢复叠加。"""

# 六阶实战两次同回合读数与卡面相符。需要恰好两张不计分，每次累积十点，
# 从触发的这一手算起。未核实的其他成长知情者不能共用这份计数。
STABLE = "稳定结构"
STEP = 10
# 七阶第 6、9 至 14 回合的实得分差表明，饱和集每满五张计分永久增加 4 点可信度。
# 第 13 回合紧随其后的成对、散证两手仍保留之前的 17 层，不能只给当手加分。
FULL = "饱和集"
FULL_STEP = 4
# 存档拒绝明显越界的记录。预留二十四回合，每回合最多七次出牌，正常八阶也低于此上限。
MAXIMUM = 24 * 7


def validate(count, held):
    """输入外部读数与已持有标记，核实计数为有来源的非负整数，再返回原值。"""
    if type(count) is not int or not 0 <= count <= MAXIMUM or count and not held:
        raise ValueError("累计效果的触发次数或持有记录异常")
    return count


def _item(state, name=STABLE):
    """根据唯一名称定位已到账的知情者。未购入时没有可继承的计数。"""
    if name not in (STABLE, FULL):
        raise ValueError("未知的累计效果")
    return next((k for k in state.get("knowers", ()) if k["name"] == name), None)


def stacks(state, name=STABLE):
    """从当前局内构筑读取已确认的累计次数，旧存档默认为零。"""
    item = _item(state, name)
    return validate(item.get("stacks", 0), True) if item else 0


def restore(state, count, name=STABLE):
    """将校验过的累计次数覆盖到唯一的持有槽，重复恢复同一条记录不增加次数。"""
    item = _item(state, name)
    validate(count, item is not None)
    if count:
        item["stacks"] = count
    elif item:
        item.pop("stacks", None)


def effect(state, detail):
    """按持有和本手真实参与牌数返回触发的知情者名称，无加成返回空。两条件在五张上限内互斥。"""
    if "计分牌" not in detail or "出牌" not in detail:
        return None
    actual, total = len(detail["计分牌"]), len(detail["出牌"])
    if not 1 <= actual <= total <= 5:
        return None
    if actual == 5 and _item(state, FULL) is not None:
        return FULL
    if total - actual == 2 and _item(state) is not None:
        return STABLE
    return None


def triggers(state, detail):
    """传入构筑和候选手牌，返回是否有累计效果，保留原布尔接口。"""
    return effect(state, detail) is not None


def advance(state, detail):
    """按一次已经结算的出牌更新独立模拟局的累计值，返回是否发生变化。"""
    name = effect(state, detail)
    if not name:
        return False
    restore(state, stacks(state, name) + 1, name)
    return True


def commit(state):
    """仅在真实牌桌推进或到达下一回合时调用。消费唯一待核标记，重复帧不再入账。"""
    name = state.pop("pending_stack", None)
    if not name:
        return False
    # 旧版内存中的真值标记只代表稳定结构，绝不能落到饱和集所在的槽位。
    if name is True:
        name = STABLE
    restore(state, stacks(state, name) + 1, name)
    return True
