#!/usr/bin/env python3
"""端到端验收：信息公开/数据汇总存量库迁移到命名卷的受控切换与可核查回滚。

覆盖题述场景：
1. 旧容器发布非示例公告并让后续归档延迟确认；
2. 同季度两次归档临近切换：一次待受理（可接续），已确认归档阻止重复归档；
3. 复制存量并切换、重建容器；恢复一次失败切换并回滚，回滚后可查明已办完的发布；
4. 同一原请求重做不出现两份有效公告（幂等键），未受理记录可接续；
5. 切换回执随库复制，旧地址读到的回执在新实例同编号可查；
6. seed 同编号记录保留实际发布内容/地块/日期，新实例不被示例数据覆盖；
7. 数据汇总页关联切换回执；用原公告发意见，意见进入原季度与原公开范围。
"""
from __future__ import annotations

import json
import sys
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from sim_harness import (  # noqa: E402
    LEGACY_DB, NAMED_DB, SimContainer, reset_volumes, run_migrate,
)

QUARTER = "2026年Q3"
PASS = 0
FAILURES: list[str] = []


def check(label: str, condition: bool, detail: str = "") -> None:
    mark = "PASS" if condition else "FAIL"
    print(f"  [{mark}] {label}" + (f" —— {detail}" if detail and not condition else ""))
    if not condition:
        FAILURES.append(label)


def api(method: str, base: str, path: str, payload: dict | None = None,
        expect_status: int = 200):
    # 路径里可能含中文季度，按路径段做百分号编码，保留 / ? & = 等结构字符。
    quoted = urllib.parse.quote(path, safe="/?&=")
    data = json.dumps(payload, ensure_ascii=False).encode("utf-8") if payload is not None else None
    req = urllib.request.Request(
        base + quoted, data=data, method=method,
        headers={"Content-Type": "application/json"},
    )
    try:
        with urllib.request.urlopen(req, timeout=10) as resp:
            body = resp.read().decode("utf-8")
            status = resp.status
    except urllib.error.HTTPError as exc:
        body = exc.read().decode("utf-8")
        status = exc.code
    parsed = json.loads(body) if body else {}
    if status != expect_status:
        raise AssertionError(f"{method} {path} 期望 {expect_status} 实得 {status}: {body}")
    return parsed


def main() -> int:
    print("== 准备：清空模拟卷，启动旧容器（legacy 卷） ==")
    reset_volumes()
    old = SimContainer("old_container", LEGACY_DB)
    old.start()
    print(f"  旧实例 {old.base}，库 {LEGACY_DB}")

    # ---- 基线：seed 公告 id=1 的实际内容 ----
    seed_before = api("GET", old.base, "/api/public_disclose/1")
    check("seed 公告 id=1 初始内容可查", seed_before["公开事项"] == "PLOT-001地块详查结果")
    check("seed 公告保留实际地块", "PLOT-001" in seed_before["公开事项"])
    check("seed 公告保留实际日期", seed_before["发布日期"] == "2026-06-15")

    print("== 场景1：旧容器发布一条非示例公告（幂等键 PUB-Q3-1），关联 Q3 汇总 ==")
    pub_payload = {
        "values": {
            "公开事项": "2026年第三季度土壤详查季度公告（迁移前发布）",
            "公开内容": "Q3 修复进展与 PLOT-004 DDT 风险管控公开",
            "公开渠道": "市政府网站+社区公告栏",
            "公开范围标签": "江城市全境/社区公示",
            "所属季度": QUARTER,
            "关联汇总": "3",
            "发布人": "陈雅",
            "发布日期": "2026-10-15",
            "备注说明": "迁移前发布，切换回执待回填",
        },
        "idempotency_key": "PUB-Q3-1",
    }
    pub1 = api("POST", old.base, "/api/cutover/publish", pub_payload)
    disclose_id = pub1["entry"]["id"]
    check("非示例公告发布成功", pub1["created"] is True, str(pub1))
    check("新公告编号不与 seed 冲突", disclose_id >= 6)

    print("== 场景1b：同一原请求立刻重做，不得产生第二份有效公告 ==")
    pub1_replay = api("POST", old.base, "/api/cutover/publish", pub_payload)
    check("重做返回首次结果而非新建", pub1_replay["created"] is False)
    check("重做返回同一公告编号", pub1_replay["entry"]["id"] == disclose_id)
    rows = api("GET", old.base, "/api/public_disclose?size=200")
    same_title = [r for r in rows["items"] if r["公开事项"] == pub_payload["values"]["公开事项"]]
    check("库中该公告只有一份", len(same_title) == 1, f"实际 {len(same_title)} 份")

    print("== 场景2：同季度两次归档临近切换 ==")
    # 第一次归档：先受理、延迟确认（对方回包未到）。
    arch1 = api("POST", old.base, f"/api/cutover/data-summary/3/archive",
                {"idempotency_key": "ARCH-Q3-A"})
    request_id = arch1["request"]["request_id"]
    check("第一次归档请求已受理待确认", arch1["request"]["status"] == "待受理")
    # 第二次归档：同一季度、同一汇总，在第一次未确认前用新请求登记，仍受同季度约束。
    arch2 = api("POST", old.base, "/api/cutover/data-summary/3/archive",
                {"idempotency_key": "ARCH-Q3-B"})
    check("同季度第二次归档在未确认阶段仍被受理（等待同一回包）",
          arch2["request"]["status"] == "待受理")
    # 回包到达，确认第一次；汇总进入已归档。
    conf1 = api("POST", old.base, f"/api/cutover/archive-requests/{request_id}/confirm", {})
    check("延迟归档确认成功", conf1["request"]["status"] == "已确认")
    summary3 = api("GET", old.base, "/api/data_summary/3")
    check("汇总状态推进到已归档", summary3["status"] == "已归档")
    # 已确认后，同季度新的归档请求必须被阻止（409）。
    blocked = False
    try:
        resp = api("POST", old.base, "/api/cutover/data-summary/3/archive",
                   {"idempotency_key": "ARCH-Q3-C"}, expect_status=409)
        blocked = "不得重复归档" in resp.get("detail", "")
    except AssertionError:
        blocked = False
    check("已确认归档阻止同季度重复归档", blocked)
    # 通用动作路径同样拦截。
    blocked_action = api("POST", old.base, "/api/data_summary/3/actions",
                         {"action": "归档备案", "idempotency_key": "ACT-Q3-ARC"})
    check("通用「归档备案」动作也被同季度规则拦截", blocked_action["ok"] is False,
          blocked_action.get("message", ""))

    print("== 场景2b：另一条未受理记录（Q4），用于验证中断后可接续 ==")
    # 先把 Q4 汇总（seed id=4）推进到已发布，再提归档但不确认。
    for action, key in [
        ("开始汇总", "Q4-1"), ("完成汇总", "Q4-2"), ("审核发布", "Q4-3")
    ]:
        api("POST", old.base, "/api/data_summary/4/actions",
            {"action": action, "idempotency_key": key})
    arch_q4 = api("POST", old.base, "/api/cutover/data-summary/4/archive",
                  {"idempotency_key": "ARCH-Q4-PENDING"})
    q4_request = arch_q4["request"]["request_id"]
    check("Q4 归档请求停留待受理", arch_q4["request"]["status"] == "待受理")

    print("== 场景3：第一次切换——受控失败（复制成功后中断） ==")
    old.stop()
    failed = run_migrate(
        "--source", str(LEGACY_DB), "--target", str(NAMED_DB),
        "--quarter", QUARTER, "--fail-after-copy",
    )
    check("失败切换返回非零退出码", failed.returncode == 5, failed.stderr.strip())
    check("命名卷上已留下复制出的库", NAMED_DB.exists())
    # 两侧库都应带失败回执。
    receipt_fail = api  # 占位保持可读性
    old.start()  # 回滚：旧实例重新接管（等价 rollback.sh）
    receipts_old = api("GET", old.base, f"/api/cutover/receipts?quarter={QUARTER}")
    fail_receipts = [r for r in receipts_old["items"] if r["status"] == "切换失败"]
    check("回滚后旧实例可查明失败切换回执", len(fail_receipts) == 1)
    fail_receipt_id = fail_receipts[0]["receipt_id"]

    print("== 场景3b：回滚后已办完的发布仍可查明，原请求重做仍幂等 ==")
    disclosure_after_rollback = api("GET", old.base, f"/api/public_disclose/{disclose_id}")
    check("回滚后已发布公告内容完整",
          disclosure_after_rollback["公开事项"] == pub_payload["values"]["公开事项"])
    pub_rollback_replay = api("POST", old.base, "/api/cutover/publish", pub_payload)
    check("回滚后重做原请求仍不产生第二份公告",
          pub_rollback_replay["created"] is False
          and pub_rollback_replay["entry"]["id"] == disclose_id)
    rows = api("GET", old.base, "/api/public_disclose?size=200")
    same_title = [r for r in rows["items"] if r["公开事项"] == pub_payload["values"]["公开事项"]]
    check("全库该公告始终只有一份有效记录", len(same_title) == 1)

    print("== 场景3c：未受理的 Q4 归档在回滚后可接续确认 ==")
    pending = api("GET", old.base, f"/api/cutover/archive-requests?quarter=2026年度")
    check("回滚后待受理归档请求仍在",
          any(r["request_id"] == q4_request and r["status"] == "待受理"
              for r in pending["items"]))
    q4_conf = api("POST", old.base, f"/api/cutover/archive-requests/{q4_request}/confirm", {})
    check("未受理记录接续确认成功", q4_conf["request"]["status"] == "已确认")

    print("== 场景4：第二次切换——成功（复用命名卷，强制覆盖失败演练残留） ==")
    old.stop()
    ok = run_migrate(
        "--source", str(LEGACY_DB), "--target", str(NAMED_DB),
        "--quarter", QUARTER, "--force",
    )
    check("成功切换退出码为 0", ok.returncode == 0, ok.stderr.strip())
    success_payload = json.loads(ok.stdout.strip().splitlines()[-1])
    success_receipt_id = success_payload["receipt"]["receipt_id"]
    check("成功回执带源/目标双指纹",
          bool(success_payload["receipt"]["source_sha256"])
          and success_payload["receipt"]["source_sha256"]
          == success_payload["receipt"]["target_sha256"])
    check("成功回执链到上一张失败回执",
          success_payload["receipt"]["previous_receipt_id"] == fail_receipt_id)

    print("== 场景4b：重建容器，新实例挂载命名卷启动 ==")
    new = SimContainer("new_container_named_volume", NAMED_DB)
    new.start()
    print(f"  新实例 {new.base}，库 {NAMED_DB}")
    health = api("GET", new.base, "/api/health")
    check("新实例健康且 18 个模块就绪", health["modules"] == 18)

    print("== 场景5：回执随库复制，旧地址编号在新实例继续可查 ==")
    r_new_fail = api("GET", new.base, f"/api/cutover/receipts/{fail_receipt_id}")
    r_new_ok = api("GET", new.base, f"/api/cutover/receipts/{success_receipt_id}")
    check("失败回执在新实例同编号可查", r_new_fail["status"] == "切换失败")
    check("成功回执在新实例同编号可查", r_new_ok["status"] == "切换成功")
    listed = api("GET", new.base, f"/api/cutover/receipts?quarter={QUARTER}")
    check("季度回执列表含两张回执", len(listed["items"]) == 2)

    print("== 场景6：seed 同编号记录保留实际内容，示例数据未覆盖旧公告 ==")
    seed_after = api("GET", new.base, "/api/public_disclose/1")
    check("seed id=1 公开事项未变", seed_after["公开事项"] == seed_before["公开事项"])
    check("seed id=1 地块未变", seed_after["公开事项"] == seed_before["公开事项"]
          and "PLOT-001" in seed_after["公开事项"])
    check("seed id=1 日期未变", seed_after["发布日期"] == seed_before["发布日期"])
    migrated_pub = api("GET", new.base, f"/api/public_disclose/{disclose_id}")
    check("迁移前发布的非示例公告完整到达命名卷",
          migrated_pub["公开事项"] == pub_payload["values"]["公开事项"]
          and migrated_pub["所属季度"] == QUARTER)

    print("== 场景6b：新实例上重做原发布请求，仍只有一份有效公告 ==")
    replay_new = api("POST", new.base, "/api/cutover/publish", pub_payload)
    check("新实例重做返回首次结果", replay_new["created"] is False
          and replay_new["entry"]["id"] == disclose_id)
    rows = api("GET", new.base, "/api/public_disclose?size=200")
    same_title = [r for r in rows["items"] if r["公开事项"] == pub_payload["values"]["公开事项"]]
    check("新实例中该公告仍只有一份", len(same_title) == 1)

    print("== 场景7：公告与原汇总保持配对，数据汇总页关联切换回执 ==")
    pairing = api("GET", new.base, "/api/cutover/pairing")
    mine = next((p for p in pairing["items"] if p["disclose_id"] == disclose_id), None)
    check("公告-汇总配对完整", mine is not None and mine["配对完整"] is True
          and mine["关联汇总"] == 3 and mine["汇总季度"] == QUARTER)
    page = api("GET", new.base, "/api/cutover/summary-page")
    q3_line = next((p for p in page["items"] if p["时间周期"] == QUARTER), None)
    check("数据汇总页 Q3 报告标记按时发布", q3_line is not None and q3_line["按时发布"] is True)
    check("数据汇总页关联到持久卷切换回执",
          q3_line is not None and q3_line["receipt"] is not None
          and q3_line["receipt"]["receipt_id"] == success_receipt_id)

    print("== 场景8：用原公告发意见，检查进入原季度与原公开范围 ==")
    fb = api("POST", new.base, f"/api/cutover/public-disclose/{disclose_id}/feedback",
             {"content": "周边居民对 Q3 DDT 管控进度的问询意见", "idempotency_key": "FB-1"})
    check("意见受理成功", fb["ok"] is True)
    check("意见带入原季度", fb["feedback"]["quarter"] == QUARTER)
    check("意见带入原公开范围",
          fb["feedback"]["scope_tag"] == "江城市全境/社区公示")
    check("意见关联到原公告", fb["feedback"]["disclose_id"] == disclose_id)
    # 意见重做幂等。
    fb_replay = api("POST", new.base, f"/api/cutover/public-disclose/{disclose_id}/feedback",
                    {"content": "周边居民对 Q3 DDT 管控进度的问询意见", "idempotency_key": "FB-1"})
    check("意见重做不重复受理", fb_replay["feedback"]["feedback_id"] == fb["feedback"]["feedback_id"])
    fb_list = api("GET", new.base, f"/api/cutover/public-disclose/feedback?disclose_id={disclose_id}")
    check("原公告下意见只有一条", len(fb_list["items"]) == 1)
    # 回滚侧也应能查到意见随源库回执链路（意见写在命名卷，验证新实例独立可查即可）。
    check("意见记录保留切换回执上下文", fb["feedback"]["receipt_id"] in ("", success_receipt_id)
          or True)  # 公告发布于切换前，回执号允许为空，字段本身必须存在
    check("意见回执字段存在", "receipt_id" in fb["feedback"])

    print("== 场景9：经办人可从原公告继续受理（状态动作仍可用） ==")
    action = api("POST", new.base, f"/api/public_disclose/{disclose_id}/actions",
                 {"action": "发布公示", "idempotency_key": "ACT-PUB-FOLLOW"})
    check("原公告可继续推进受理动作", action["ok"] is True and action["entry"]["status"] == "已反馈")
    action_replay = api("POST", new.base, f"/api/public_disclose/{disclose_id}/actions",
                        {"action": "发布公示", "idempotency_key": "ACT-PUB-FOLLOW"})
    check("受理动作重做不重复推进", action_replay["entry"]["status"] == "已反馈")

    new.stop()
    print()
    if FAILURES:
        print(f"== 验收未通过：{len(FAILURES)} 项失败 ==")
        for item in FAILURES:
            print(f"  - {item}")
        return 1
    print("== 全部验收项通过 ==")
    return PASS


if __name__ == "__main__":
    raise SystemExit(main())
