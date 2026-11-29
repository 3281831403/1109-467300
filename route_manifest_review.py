import sys
from math import gcd, lcm

from strictyaml import Int, UniqueSeq, as_document, load

HASH_SPACE = 2**32

OLD_ROUTES = ["01", "2", "1", "3", "02", "03"]
SLOT_CANDIDATES = [9, 12]
SPELLINGS_FULL = {
    1: ["1", "01", "001", "+1"],
    2: ["2", "02", "002", "+2"],
    3: ["3", "03", "003", "+3"],
}
SPELLINGS_NO_PLUS2 = {
    1: ["1", "01", "001", "+1"],
    2: ["2", "02", "002"],
    3: ["3", "03", "003", "+3"],
}


def load_routes(texts):
    yaml_text = "\n".join("- " + t for t in texts) + "\n"
    return load(yaml_text, UniqueSeq(Int())).data


def find_witness(old, m):
    n = len(old)
    for r in range(lcm(n, m)):
        if old[r % n] != old[(r % m) % n]:
            return (r % m, r)
    return None


def decide(old, m, spellings):
    n = len(old)
    g = gcd(n, m)
    if lcm(n, m) > HASH_SPACE:
        return ("驳回", m, [], f"lcm({n},{m}) 超过 32 位散列空间，剩余类方法不闭合")
    if not all(old[j] == old[j % g] for j in range(n)):
        h1, h2 = find_witness(old, m)
        return (
            "驳回", m, [],
            f"旧清单不以 gcd({n},{m})={g} 为周期：散列 {h1} 与 {h2} 在新清单同槽 "
            f"{h1 % m}，旧清单却进线路 {old[h1 % n]} 和 {old[h2 % n]}",
        )
    new_values = [old[i % n] for i in range(m)]
    needed = {}
    for v in new_values:
        needed[v] = needed.get(v, 0) + 1
    for v, c in sorted(needed.items()):
        allowed = spellings.get(v, [])
        if len(allowed) < c:
            return (
                "驳回", m, [],
                f"线路 {v} 占 {c} 槽，需要 {c} 种互异写法，名单只剩 {len(allowed)} 种: {allowed}",
            )
    pool = {v: list(ss) for v, ss in spellings.items()}
    texts = [pool[v].pop(0) for v in new_values]
    if len(set(texts)) != len(texts):
        return ("驳回", m, [], "不同线路的写法原文发生冲突")
    return ("可发布", m, texts, "")


def emit_and_verify(texts, old):
    doc = as_document(list(texts), UniqueSeq(Int()))
    yaml_text = doc.as_yaml()
    parsed = load(yaml_text, UniqueSeq(Int())).data
    n, m = len(old), len(parsed)
    assert all(parsed[r % m] == old[r % n] for r in range(lcm(n, m)))
    return yaml_text, parsed


def main():
    old = load_routes(OLD_ROUTES)
    print(f"旧清单可打开，解析为 {old}，共 {len(old)} 槽")
    for label, spellings in (("完整写法名单", SPELLINGS_FULL), ("撤回 +2", SPELLINGS_NO_PLUS2)):
        print(f"\n== {label} ==")
        for m in SLOT_CANDIDATES:
            verdict, slot, texts, reason = decide(old, m, spellings)
            print(f"[{slot} 槽] {verdict} {reason}")
            if verdict == "可发布":
                yaml_text, parsed = emit_and_verify(texts, old)
                print("  routes: " + ", ".join(texts))
                print(f"  as_document 产出并回读成功: {parsed}")
                for h in (0, 7, 9, HASH_SPACE - 1):
                    print(f"  核对散列 h={h}: 旧->线路 {old[h % len(old)]}, 新->线路 {parsed[h % slot]}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
