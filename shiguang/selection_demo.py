"""Fixed synthetic offline rehearsal. No user input or database path."""
from lmc5.shiguang_selection import SelectionLab


def main():
    with SelectionLab() as lab:
        def show(label, result, expected):
            if result.action != expected:
                raise AssertionError((label, result.action, expected))
            print(f"{label} → {result.reason}")
            return result.ticket

        def observe(n, text, expected, slot="drink", source="chatgpt"):
            return show(text, lab.observe(role="user", source=source, turn_id=str(n),
                                          slot=slot, text=text), expected)

        print("拾光 · 自主记忆演练   /   仅虚构样本，退出即清空")
        observe(1, "嗯嗯。", "skip", "smalltalk")
        observe(2, "我们第一次看到了蓝彗星！", "review", "comet")
        observe(3, "这件事别记了。", "veto", "comet")
        if lab.pending() or lab.history("comet"):
            raise AssertionError("veto did not clear pending topic")
        observe(4, "我喜欢喝红茶。验证码是样例。", "block")
        print("模拟授权   /   只允许自动新增饮品偏好")
        lab.allow_new_preference("drink", True)
        observe(5, "我喜欢画画。", "review", "hobby")
        observe(6, "我喜欢喝红茶。", "saved")
        observe(7, "我喜欢喝红茶。", "duplicate", source="operit")
        b = observe(8, "我喜欢喝绿茶。", "review", source="operit")
        c = observe(9, "我喜欢喝白茶。", "review")
        show("确认绿茶", lab.decide(b, approve=True), "saved")
        show("再确认旧的白茶候选", lab.decide(c, approve=True), "conflict")
        d = observe(10, "我喜欢喝红茶。", "review")
        show("确认改回红茶", lab.decide(d, approve=True), "saved")
        print("饮品历史   /   " + " → ".join(r.content for r in lab.history("drink")))
        lab.forget("drink")
        if lab.history("drink"):
            raise AssertionError("history still present")
        print("清除饮品主题   /   历史 0 条")
        observe(11, "我喜欢喝绿茶。", "skip", source="operit")


if __name__ == "__main__":
    main()
