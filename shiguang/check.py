"""Run from the LMC-5 checkout with PYTHONPATH=src python3 -B shiguang/check.py [--baseline]."""
import json
import sqlite3
import subprocess
import sys
import tempfile
from pathlib import Path
from lmc5.store import MemoryStore
from lmc5.shiguang import ShiguangStore

BASELINE = "--baseline" in sys.argv
Store = MemoryStore if BASELINE else ShiguangStore


def probe(path):
    with Store(path) as db:
        return [h.record.id for h in db.recall_hits("星砂糕", trace=False)]


def run(path):
    results = {}

    def check(name, ok, evidence):
        results[name] = {"pass": bool(ok), "evidence": evidence}

    with Store(path) as db:
        db.init()

        def add(title, body, key=None):
            record, _ = db.add_memory(title=title, content=body, fact_key=key,
                                      source="synthetic", thread="demo")
            return record.id

        def ids(query, expand=True):
            return [h.record.id for h in db.recall_hits(
                query, limit=5, expand_relations=expand, trace=False)]

        cake = add("星砂糕", "雨后在南桥买了桂花口味的糕点。")
        other = add("星砂灯", "北桥挂起蓝色的纸灯。")
        hits = ids("星砂糕")
        check("中文首位", hits[:1] == [cake], hits)
        hits = ids("下过雨去桥边买的甜食叫什么")
        check("改写提问", hits[:1] == [cake] and other not in hits, hits)
        hits = ids("月球温室")
        check("无关问题", not hits, hits)

        person = add("方栩", "钟表师。")
        event = add("秋季集市", "参加旧物交换。")
        item = add("铜哨", "装在绒布袋里。")
        decoy = add("纸鸢", "未经证实的赠品。")
        db.add_relation(person, event, "same_person")
        db.add_relation(event, item, "same_event")
        db.add_relation(event, decoy, "contradicts")
        direct = ids("方栩", False)
        linked = ids("方栩")
        check("人物到事件再到物品", direct == [person] and
              set(linked) == {person, event, item} and decoy not in linked,
              {"direct": direct, "linked": linked})

        requests = []

        def tea(value):
            if BASELINE:
                return add("试饮偏好", value, "demo.tea")
            record, _ = db.write_fact(
                request_id=f"tea-{len(requests)}", source="synthetic",
                base_id=requests[-1] if requests else None, fact_key="demo.tea",
                title="试饮偏好", content=value, thread="demo")
            requests.append(record.id)
            return record.id

        a = tea("红茶")
        b = tea("绿茶")
        current = ids("试饮偏好")
        old = db.get_memory(a)
        check("更新保留历史", current == [b] and not old.active_fact
              and old.status == "superseded" and old.content == "红茶",
              {"current": current, "old": old.status})
        again = tea("绿茶")
        check("连续重复", again == b and ids("试饮偏好") == [b], again)
        c = tea("红茶")
        current = ids("试饮偏好")
        check("恢复原偏好", current == [c] and db.get_memory(c).active_fact
              and not db.get_memory(b).active_fact,
              {"ids": [a, b, c], "current": current})

    cmd = [sys.executable, "-B", str(Path(__file__).resolve()), "--probe", str(path)]
    if BASELINE:
        cmd.append("--baseline")
    proc = subprocess.run(cmd, capture_output=True, text=True, check=True, timeout=30)
    reopened = json.loads(proc.stdout)
    check("跨进程重开", reopened[:1] == [cake], reopened)
    print(json.dumps({"store": Store.__name__, "sqlite": sqlite3.sqlite_version, "checks": results},
                     ensure_ascii=False, indent=2))
    return 0 if all(row["pass"] for row in results.values()) else 1


if __name__ == "__main__":
    if len(sys.argv) >= 3 and sys.argv[1] == "--probe":
        print(json.dumps(probe(sys.argv[2])))
    else:
        with tempfile.TemporaryDirectory(prefix="shiguang-") as folder:
            sys.exit(run(Path(folder) / "demo.sqlite"))
