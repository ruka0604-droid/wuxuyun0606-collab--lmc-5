"""Fixed synthetic exercise. No interactive input, network or persistent key."""
from pathlib import Path
import secrets
import tempfile

from lmc5.shiguang import ShiguangStore
from lmc5.shiguang_queue import ReviewQueue


def main():
    with tempfile.TemporaryDirectory() as folder, ShiguangStore(":memory:") as receiver:
        receiver.init()
        path = Path(folder) / "isolated"
        now = [1000]
        options = dict(key=secrets.token_bytes(32), binding=secrets.token_bytes(16),
                       clock=lambda: now[0])
        queue = ReviewQueue.create(path, **options)

        def turn(n, slot, text):
            return queue.observe(source="operit", role="user", turn_id=str(n),
                                 slot=slot, text=text)

        print("离线演练 · 虚构语料，模拟时钟")
        print("短暂心情  /", turn(1, "mood", "今天我很开心。").reason)
        a = turn(2, "fruit", "我喜欢吃星星果。")
        b = turn(3, "art", "我一直喜欢画画。")
        c = turn(4, "park", "我们约好周末去月光公园。")
        for p in queue.items():
            print(p.priority, " /", p.content, " /", p.cue)
        queue.decide(a.ticket, approve=True)
        queue.decide(b.ticket, approve=True, hold_overnight=True)
        queue.decide(c.ticket, approve=True, hold_overnight=True)
        print("临时反悔  /", turn(5, "park", "刚才那句收回").reason)
        del queue
        now[0] += 12 * 3600
        queue = ReviewQueue(path, **options)
        print("模拟 12 小时后重新打开  /  剩余", len(queue.items()), "条")
        for label, item, expected in (("默认到期", a, "invalid"),
                                      ("撤回", c, "invalid"),
                                      ("明确同意隔夜暂存", b, "sent"),
                                      ("再次重试", b, "invalid")):
            result = queue.deliver_demo(item.ticket, receiver)
            if result.action != expected:
                raise AssertionError(label)
            print(label, " /", result.reason)
        rows = receiver.list_recent()
        if len(rows) != 1 or rows[0].content != "我一直喜欢画画" or queue.items():
            raise AssertionError("final state mismatch")
        print("接收端仅有一条  /", rows[0].content)


if __name__ == "__main__":
    main()
