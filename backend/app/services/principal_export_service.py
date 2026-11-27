"""数据统计导出汇总：复用页面统计，不接受客户端传入数量。"""

from collections import Counter
from datetime import date, datetime
from zoneinfo import ZoneInfo

from app.services.principal_mobile_service import overview_metrics
from app.services.principal_response_service import invite_record_rows


def export_group(query) -> str:
    if query.tab == "conversion":
        return ""
    if query.export_group:
        return query.export_group
    if query.export_view == "traffic":
        return "traffic"
    if query.export_view in {"invite_arrivals", "invite_initiated", "invite_records"}:
        return "invite"
    if query.tab == "orders" and query.include_overview:
        return "deals"
    return "courses" if query.tab == "overview" else ""


def export_filename(result: dict, query) -> str:
    titles = {"traffic": "承接人数" if query.person_view == "handler" else "引流人数", "invite": "邀约到店", "participation": "活动参与",
              "courses": "课程数据", "deals": "成交量"}
    title = titles.get(export_group(query), "转化分析" if query.tab == "conversion" else "课程数据")
    if query.export_view == "invite_records":
        title = "发起邀约" if query.invite_view == "initiated" else "本期预约"
    if query.tab == "orders":
        title = "成交量"
    today = datetime.now(ZoneInfo("Asia/Shanghai")).date()
    period = result.get("breakdown", {}).get("record_period") or {}
    start = date.fromisoformat(period["from"]) if period.get("from") else query.date_from or date(2026, 1, 1)
    end = date.fromisoformat(period["to"]) if period.get("to") else min(query.date_to or today, today)
    if query.export_view == "invite_records":
        end = query.date_to or today
    if start == date.min:
        start = date(2026, 1, 1)
    def label(day):
        return f"{day.year}年{day.month}月{day.day}日"
    return f"{title}_{label(start)}至{label(end)}.xlsx"


def summary_rows(result: dict, query, group: str) -> list[list]:
    """保留各维度自己的统计口径，不把多标签、多老师等重叠数量相加冒充总数。"""
    if not group:
        return []
    summary = result.get("summary") or {}
    scope = result.get("list_summary") or {}
    breakdown = result.get("breakdown") or {}
    rows = []

    def add(category, label, value, unit):
        rows.append([category, label, f"{value or 0} {unit}"])

    def options(category, items, unit="人"):
        for item in items or []:
            add(category, item.get("label") or item["key"], item.get("count"), unit)

    if group == "traffic":
        handler_view = query.person_view == "handler"
        label = "承接人数" if handler_view else "引流人数"
        add("总数", label, summary.get(label), "人")
        metrics = overview_metrics(breakdown, query.detail_picks or query.breakdown)
        funnel = metrics["traffic_funnel"]
        if handler_view:
            add("总数", "成交总计", metrics["traffic_deals"], "笔")
        if metrics["traffic_count"]:
            funnel_label = "承接漏斗" if handler_view else "引流漏斗"
            add(funnel_label, "邀约数（含已取消与下月）", funnel["invited"], "人")
            add(funnel_label, "取消", funnel["cancelled"], "人")
            add(funnel_label, "下月", funnel["next_month"], "人")
            rate = round(funnel["invited"] * 100 / metrics["traffic_count"], 1)
            rows.append([funnel_label, "邀约率（含已取消与下月）", f"{rate:g}%"])
            for key, label in (("arrived", "实际到场数"), ("experience", "体验数"), ("conversion", "转化数"),
                               ("upsell", "升单数"), ("repurchase", "复购数")):
                add(funnel_label, label, funnel[key], "人")
        options("引流人", breakdown.get("traffic"))
        filters = breakdown.get("traffic_filters") or {}
        for key, label in (("identity", "会员身份"), ("card_status", "当前卡次"), ("upsell", "升单情况"),
                           ("source", "流量来源"), ("tag", "客户标签")):
            options(label, filters.get(key))
    elif group == "invite":
        picks = query.detail_picks or query.breakdown
        metrics = overview_metrics(breakdown, picks)
        if query.export_view == "invite_records" and query.invite_view == "arrive":
            booking = metrics["booking"]
            add("总数", "本期预约人数", booking["people"], "人")
            add("总数", "本期预约次数", booking["times"], "次")
            add("总数", "取消人数", booking["cancel_people"], "人")
            add("总数", "取消次数", booking["cancel_times"], "次")
        elif query.export_view == "invite_records":
            add("总数", "发起邀约数", metrics["initiated_times"], "次")
            add("总数", "发起邀约人数", metrics["initiated_people"], "人")
            add("总数", "取消人数", metrics["initiated_cancel_people"], "人")
            add("总数", "取消次数", metrics["initiated_cancel_times"], "次")
        else:
            add("总数", "发起邀约数", metrics["initiated_times"], "次")
            add("总数", "本期总预约", metrics["invite"]["arrive_count"]["people"], "人")
        if query.export_view != "invite_records":
            for key, label in (("cancel_count", "取消"), ("no_show_count", "未到店"), ("arrive_count", "已到店")):
                add("到店状态", label, metrics["invite"][key]["times"], "次")
        invite_filters = breakdown.get("invite_filters")
        if query.export_view == "invite_records" and query.invite_view == "arrive":
            inviters = breakdown.get("booking_inviters") or []
            if invite_filters:
                records = invite_record_rows(breakdown, query.model_copy(update={"arrival_view": "date"}), picks)
                counts = Counter(record.get("arrive_inviter") or "未配置" for record in records)
                inviters = [{"key": name, "label": name, "count": count} for name, count in counts.most_common()]
            options("邀约人 · 预约", inviters, "次")
        else:
            selected_inviters = {pick.partition(":")[2] for pick in picks if pick.startswith("inviter:")}
            for item in breakdown.get("invite_inviters") or []:
                if not selected_inviters or item["key"] in selected_inviters:
                    add("邀约人 · 发起邀约", item["label"], item.get("initiated_count"), "次")
        if query.export_view == "invite_records" and invite_filters:
            booking_view = query.invite_view == "arrive"
            traffic_label = "引流人 · 预约到访" if booking_view else "引流人 · 发起邀约"
            for prefix, label, unit in (("traffic", traffic_label, "次"), ("identity", "会员身份", "人")):
                selected = {pick.partition(":")[2] for pick in picks if pick.startswith(f"{prefix}:")}
                items = invite_filters.get(f"booking_{prefix}" if booking_view else prefix, [])
                options(label, [item for item in items if not selected or item["key"] in selected], unit)
        else:
            for item in breakdown.get("invite_traffic", breakdown.get("traffic", [])):
                add("引流人 · 预约到访", item["label"], item.get("invite_count"), "次")
    elif group == "deals":
        add("总数", "成交量", scope.get("成交量", summary.get("交易笔数")), "笔")
        add("总数", "总成交人数", scope.get("成交人数", summary.get("成交人数")), "人")
        if "升单人" in scope:
            add("总数", "升单人数", scope["升单人"], "人")
        options("付费项目", breakdown.get("deals"), "笔")
        for product in breakdown.get("deals") or []:
            options(f"卡种 · {product['label']}", product.get("subtypes"), "笔")
        options("购买类型", breakdown.get("buys"), "笔")
    elif group == "courses":
        add("总数", "课程数", scope.get("课程数", summary.get("课程数")), "场")
        add("总数", "课时数", scope.get("课时数", summary.get("课时数")), "课时")
        for key, label, unit in (("服务总人数", "服务人数", "人"), ("服务人次", "服务人次", "人次")):
            if key in scope:
                add("总数", label, scope[key], unit)

        def course_options(category, items):
            for item in items or []:
                text = f"{item.get('count') or 0} 场 · {item.get('hours') or 0} 课时"
                rows.append([category, item["label"], text])

        courses = breakdown.get("courses") or {}
        course_options("活动类型", courses.get("by_type"))
        for activity in courses.get("by_type") or []:
            label = "沙龙类型" if activity["key"] == "沙龙活动" else "课程名称"
            course_options(f"{label} · {activity['label']}", activity.get("subtypes"))
        course_options("课程老师", courses.get("by_teacher"))
    elif group == "participation":
        participation = breakdown.get("participation") or {}

        def participation_options(category, items):
            for item in items or []:
                text = (f"{item.get('count') or 0} 次 · {item.get('people') or 0} 人；"
                        f"案主 {item.get('owner_count') or 0} 次 / {item.get('owner_people') or 0} 人；"
                        f"参与者 {item.get('participant_count') or 0} 次 / {item.get('participant_people') or 0} 人")
                rows.append([category, item["label"], text])

        participation_options("总数", [{"label": "活动参与", **participation.get("totals", participation.get("overall", {}))}])
        participation_options("活动类型", participation.get("by_type"))
        for activity in participation.get("by_type") or []:
            participation_options(f"沙龙类型 · {activity['label']}", activity.get("subtypes"))
        participation_options("参与者", participation.get("by_participant"))
    # 每个下拉维度只占一行，选项名和数量在同一个单元格内分行显示。
    compact = []
    grouped = {}
    for category, label, value in rows:
        if category == "总数":
            compact.append([category, label, value])
            continue
        if category not in grouped:
            grouped[category] = []
            compact.append([category, grouped[category], ""])
        grouped[category].append(f"{label} {value}")
    return [[category, "\n".join(label) if isinstance(label, list) else label, value]
            for category, label, value in compact]
