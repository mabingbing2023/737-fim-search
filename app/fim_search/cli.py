"""Command line search: uv run python -m fim_search.cli "query" [--aircraft B-208V]."""
import argparse

from .search import Searcher

KIND_LABELS = {
    "fault_code": "故障代码", "cabin_fault_code": "客舱故障代码", "maint_msg": "维护信息",
    "fim_task": "FIM任务号", "amm_ref": "AMM任务引用", "circuit_breaker": "跳开关", "text": "全文",
    "semantic": "语义相似", "zh_title": "中文标题", "frm": "机组报告", "feedback": "以往答案",
}
APPLICABILITY_LABELS = {"applicable": "", "conditional": " [有条件适用]", "unknown": " [有效性未知]",
                        "not_applicable": " [不适用]"}


def main() -> None:
    parser = argparse.ArgumentParser(description="检索 737 FIM 排故程序")
    parser.add_argument("query", nargs="+")
    parser.add_argument("-a", "--aircraft", help="注册号或有效性代码，如 B-208V / 001")
    parser.add_argument("-n", "--limit", type=int, default=10)
    args = parser.parse_args()

    from .userdata import load_feedback
    searcher = Searcher()
    searcher.set_feedback(load_feedback())
    result = searcher.search(" ".join(args.query), aircraft=args.aircraft, limit=args.limit)
    if result.detected:
        print("识别到：" + "，".join(f"{KIND_LABELS[m.kind]} {m.detail}" for m in result.detected))
    if result.groups:
        print("检索词：" + "  ".join(
            f"{g.source}→{'/'.join(g.variants[:3])}" + ("" if g.required else "(可选)")
            for g in result.groups if g.source != g.variants[0]))
    if result.unknown:
        print("词典未收录：" + "、".join(result.unknown) + "（可补充到 用户数据/user_glossary.csv）")
    for m in result.airline_method:
        print(f"（{KIND_LABELS[m.kind]} {m.detail}：手册中没有对应的 FIM 任务）")
    if result.hidden:
        print(f"（另有 {result.hidden} 条结果不适用于 {args.aircraft}，已隐藏）")
    if not result.hits:
        print("没有找到匹配的排故程序。")
    for i, h in enumerate(result.hits, 1):
        print(f"\n{i:>2}. {h.ref}  {h.title}{APPLICABILITY_LABELS[h.applicability]}")
        print(f"    {h.file} 第 {h.start_page}-{h.end_page} 页  有效性：{'; '.join(h.effectivity)}")
        for m in h.matches[:3]:
            print(f"    · {KIND_LABELS[m.kind]}：{m.detail[:110]}")


if __name__ == "__main__":
    main()
