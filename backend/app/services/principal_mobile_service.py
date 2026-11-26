"""数据统计小程序视图：复用同一分析口径，只向手机发送当前页。"""

from collections import Counter
from math import ceil

NUMERIC_SORT_FIELDS = {
    "deals", "invite_count", "initiated_count", "cancel_count", "no_show_count",
    "arrive_count", "activity_count", "same_day_deals", "visit_interval",
}


def _sort_value(row: dict, field: str):
    value = row.get(field)
    if field in NUMERIC_SORT_FIELDS:
        try:
            return float(str(value or 0).removesuffix("天"))
        except (TypeError, ValueError):
            return 0.0
    if isinstance(value, list):
        return "、".join(str(item) for item in value)
    return str(value or "")


def selected_customers(breakdown: dict, picks: list[str], *, source="traffic") -> list[dict]:
    selected = {}
    for pick in picks:
        prefix, _, value = pick.partition(":")
        selected.setdefault(prefix, set()).add(value)
    rows = []
    by_id = {}
    for group in breakdown.get(source, breakdown.get("traffic", [])):
        for customer in group.get("customers", []):
            row = {**customer, "referrer": group["label"]}
            if selected.get("traffic") and row["referrer"] not in selected["traffic"]:
                continue
            if selected.get("identity") and row.get("identity", "") not in selected["identity"]:
                continue
            if selected.get("card_status") and row.get("card_status", "") not in selected["card_status"]:
                continue
            if selected.get("source") and row.get("traffic_source", "") not in selected["source"]:
                continue
            if selected.get("tag") and not selected["tag"].intersection(row.get("tags") or []):
                continue
            if selected.get("inviter") and not selected["inviter"].intersection(row.get("inviters") or []):
                continue
            levels = row.get("upsell_levels") or []
            applicable_levels = levels if breakdown.get("purchase_rules_configured") else levels[-1:]
            if selected.get("upsell") and not any(level["key"] in selected["upsell"] for level in applicable_levels):
                continue
            customer_id = row.get("id")
            if customer_id and customer_id in by_id:
                existing = by_id[customer_id]
                existing["referrer"] = "、".join(dict.fromkeys([*existing["referrers"], group["label"]]))
                existing["referrers"] = list(dict.fromkeys([*existing["referrers"], group["label"]]))
            else:
                row["referrers"] = [group["label"]]
                rows.append(row)
                if customer_id:
                    by_id[customer_id] = row
    return rows


def traffic_quick_filter(rows: list[dict], quick: str) -> list[dict]:
    if not quick:
        return rows
    filtered = []
    for row in rows:
        if quick in {"initiated", "invite", "cancel", "no_show", "arrive"} and row["referrer"] == "未配置":
            continue
        if quick == "deals":
            keep = int(row.get("deals") or 0) > 0
        elif quick == "referral_invited":
            keep = int(row.get("referral_invited_count", row.get("initiated_count", (row.get("invite_count") or 0) + (row.get("cancel_count") or 0))) or 0) > 0
        elif quick == "referral_arrived":
            keep = int(row.get("referral_arrived_count", row.get("arrive_count") or 0) or 0) > 0
        elif quick.startswith("stage:"):
            stage = quick[6:]
            keep = any(level.get("key") == stage for level in row.get("upsell_levels") or []) or (stage == "upsell" and bool(row.get("is_upsell")))
        elif quick.startswith("product:"):
            keep = any(product.get("key") == quick[8:] for product in row.get("products") or [])
        elif quick.startswith("subtype:"):
            keep = any(subtype.get("key") == quick[8:] for subtype in row.get("subtypes") or [])
        else:
            field = {"initiated": "initiated_count", "invite": "invite_count", "cancel": "cancel_count",
                     "no_show": "no_show_count", "arrive": "arrive_count"}.get(quick)
            keep = field is None or int(row.get(field) or 0) > 0
        if keep:
            filtered.append(row)
    return filtered


def _small_customer(row: dict) -> dict:
    return {key: ("、".join(value) if key == "tags" and isinstance(value, list) else value)
            for key, value in row.items()
            if key not in {"products", "subtypes", "upsell_levels", "arrival_records", "invite_visits", "inviters"}}


def _booking_customers(breakdown: dict, picks: list[str]) -> list[dict]:
    rows = selected_customers(breakdown, picks, source="invite_traffic")
    inviters = {pick.partition(":")[2] for pick in picks if pick.startswith("inviter:")}
    if not inviters:
        return rows
    matched = []
    for row in rows:
        if "invite_visits" not in row:
            matched.append(row)
            continue
        records = [record for record in invitation_records(row)
                   if (record.get("arrive_inviter") or "未配置") in inviters]
        if not records:
            continue
        counts = Counter(record.get("status", "arrived") for record in records)
        matched.append({**row, "invite_visits": records,
                        "invite_count": len(records) - counts["cancelled"], "cancel_count": counts["cancelled"],
                        "arrive_count": counts["arrived"], "no_show_count": counts["no_show"]})
    return matched


def _initiator_groups(breakdown: dict, picks: list[str]) -> list[dict]:
    inviters = {pick.partition(":")[2] for pick in picks if pick.startswith("inviter:")}
    groups = [group for group in (breakdown.get("invite_inviters") or []) if not inviters or group["key"] in inviters]
    referrers = [pick for pick in picks if pick.startswith("traffic:")]
    if not referrers:
        return groups
    customer_ids = {row["id"] for row in selected_customers(breakdown, referrers, source="invite_traffic")}
    matched = []
    for group in groups:
        records = [record for record in (group.get("records") or []) if record.get("customer_id") in customer_ids]
        if records:
            counts = Counter(record.get("status") for record in records)
            matched.append({**group, "records": records, "count": len({record["customer_id"] for record in records}),
                            "initiated_count": len(records), "invite_count": len(records), "cancel_count": counts["cancelled"],
                            "no_show_count": counts["no_show"], "arrive_count": counts["arrived"]})
    return matched


def overview_metrics(breakdown: dict, picks: list[str], customers=None) -> dict:
    """两端卡片共用汇总，不要求浏览器下载客户全集来计算。"""
    if customers is None:
        customers = selected_customers(breakdown, picks)
    invite_customers = _booking_customers(breakdown, picks) if "invite_traffic" in breakdown else customers
    products = Counter()
    levels = Counter()
    for customer in customers:
        for product in customer.get("products") or []:
            products[(product["key"], product["label"])] += int(product.get("count") or 0)
        for level in customer.get("upsell_levels") or []:
            levels[level["key"]] += 1
    chosen_inviters = _initiator_groups(breakdown, picks)
    initiated_records = [
        record for group in chosen_inviters
        for record in group.get("records") or []
        if record.get("customer_id")
    ]
    referral_invited = sum(
        int(row.get("referral_invited_count", row.get("initiated_count", (row.get("invite_count") or 0) + (row.get("cancel_count") or 0))) or 0) > 0
        for row in customers
    )
    referral_effective_invited = sum(
        int(row.get("referral_effective_invited_count", row.get("invite_count") or 0) or 0) > 0
        for row in customers
    )
    referral_arrived = sum(
        int(row.get("referral_arrived_count", row.get("arrive_count") or 0) or 0) > 0
        for row in customers
    )
    rules_configured = bool(breakdown.get("purchase_rules_configured"))
    mobile = {
        "traffic_count": len(customers),
        "traffic_deals": sum(int(row.get("deals") or 0) for row in customers),
        "traffic_products": [{"key": key, "label": label, "count": count}
                             for (key, label), count in products.most_common()],
        "traffic_levels": [{**level, "count": levels[level["key"]]}
                           for level in breakdown.get("traffic_upsell_levels") or []] if rules_configured or any(key == "membership" for key, _ in products) else [],
        "traffic_funnel": {
            "invited": referral_invited,
            "effective_invited": referral_effective_invited,
            "arrived": referral_arrived,
            "cancelled": sum(bool(row.get("referral_cancelled_count")) for row in customers),
            "next_month": sum(bool(row.get("referral_next_month_count")) for row in customers),
            "experience": levels["experience"],
            "conversion": levels["conversion"],
            "upsell": levels["upsell"] if rules_configured else sum(bool(row.get("is_upsell")) for row in customers),
            "repurchase": levels["repurchase"],
        },
        "invite": {
            key: {"times": sum(int(row.get(key) or 0) for row in invite_customers),
                  "people": sum(int(row.get(key) or 0) > 0 for row in invite_customers)}
            for key in ("invite_count", "cancel_count", "no_show_count", "arrive_count")
        },
        "initiated_times": sum(int(group.get("initiated_count") or 0) for group in chosen_inviters),
        "initiated_people": len({record["customer_id"] for record in initiated_records}),
        "initiated_cancel_times": sum(record.get("status") == "cancelled" for record in initiated_records),
        "initiated_cancel_people": len({record["customer_id"] for record in initiated_records if record.get("status") == "cancelled"}),
        "initiated_no_show_people": len({record["customer_id"] for record in initiated_records if record.get("status") == "no_show"}),
        "initiated_arrive_people": len({record["customer_id"] for record in initiated_records if record.get("status") == "arrived"}),
    }
    mobile["invite_total"] = sum(mobile["invite"][key]["times"] for key in ("cancel_count", "no_show_count", "arrive_count"))
    # 旧小程序直接读取 invite_total 和 invite_people，两者都覆盖全部预约状态。
    mobile["invite_people"] = sum(any(int(row.get(key) or 0) > 0 for key in ("cancel_count", "no_show_count", "arrive_count"))
                                  for row in invite_customers)
    mobile["invite"]["invited_count"] = {
        "times": mobile["invite_total"],
        "people": mobile["invite_people"],
    }
    mobile["booking"] = {
        "people": mobile["invite"]["invited_count"]["people"],
        "times": mobile["invite"]["invited_count"]["times"],
        "cancel_people": mobile["invite"]["cancel_count"]["people"],
        "cancel_times": mobile["invite"]["cancel_count"]["times"],
    }
    return mobile


def compact_breakdown(breakdown: dict) -> dict:
    """筛选项只含名称与汇总，客户和逐次邀约记录仅由明细接口返回。"""
    compact_traffic = []
    for group in breakdown.get("traffic") or []:
        group_customers = group.get("customers") or []
        consumers = [row for row in group_customers if int(row.get("deals") or 0) > 0]
        first_level = (breakdown.get("traffic_upsell_levels") or [{}])[0].get("key")
        compact_traffic.append({key: value for key, value in group.items() if key != "customers"} | {
            "trial_count": sum((any(level["key"] == "experience" for level in row.get("upsell_levels") or []) if breakdown.get("purchase_rules_configured") else len(row.get("upsell_levels") or []) == 1 and row["upsell_levels"][0]["key"] == first_level)
                               for row in group_customers) if first_level else 0,
            "consumer_count": len(consumers),
            "upsell_count": sum(bool(row.get("is_upsell")) for row in consumers),
        })
    compact = {**breakdown, "traffic": compact_traffic,
               "invite_inviters": [{key: value for key, value in item.items() if key != "records"}
                                   for item in breakdown.get("invite_inviters") or []]}
    if "participation" in compact:
        compact["participation"] = {key: value for key, value in compact["participation"].items() if key != "members"}
    if "invite_traffic" in compact:
        compact["invite_traffic"] = [{key: value for key, value in group.items() if key != "customers"}
                                     for group in compact["invite_traffic"]]
    return compact


def mobile_result(result: dict, query) -> dict:
    """沿用同一次分析所得全量统计，按手机当前板块裁剪网络响应。"""
    breakdown = result.get("breakdown") or {}
    picks = query.breakdown or []
    customers = selected_customers(breakdown, picks)
    mobile = overview_metrics(breakdown, picks, customers)
    group = query.mobile_group
    if group == "participation":
        from app.services.principal_response_service import _participation_rows
        from app.services.principal_service import _collate

        rows = sorted(_participation_rows(breakdown, query), key=lambda row: (-row["count"], _collate(row["name"]), row["id"]))
        total = len(rows)
        pages = max(1, ceil(total / query.page_size))
        page = min(query.page, pages)
        return {**result, "breakdown": compact_breakdown(breakdown),
                "items": rows[(page - 1) * query.page_size:page * query.page_size], "total": total,
                "page": page, "total_pages": pages, "mobile": mobile}
    if group == "traffic":
        rows = traffic_quick_filter(customers, query.mobile_quick_filter)
    elif group == "invite_arrive" and query.arrival_view == "date_group":
        from app.services.principal_response_service import _arrival_date_groups

        # 按天分页，含未到店和已取消；不按列表字段重排，避免把同一天拆开。
        rows = _arrival_date_groups(_booking_customers(breakdown, picks))
    elif group == "invite_arrive":
        rows = [value for row in _booking_customers(breakdown, picks) if (value := invitation_customer(row))]
        if query.arrival_view == "date":
            rows = [{**row, "customer_id": row["id"], **record}
                    for row in rows for record in invitation_records(row)]
        else:
            rows = [{**row, "customer_id": row["id"]} for row in rows]
    elif group == "invite_initiated":
        chosen_inviters = _initiator_groups(breakdown, picks)
        rows = [{**item, "id": f"inviter:{item['key']}", "name": item["label"]} for item in chosen_inviters]
    else:
        rows = result.get("items") or []
    if group in {"traffic", "invite_arrive", "invite_initiated"}:
        if query.arrival_view != "date_group":
            if query.sort_by:
                rows.sort(key=lambda row: _sort_value(row, query.sort_by), reverse=query.sort_order == "desc")
            elif group == "invite_arrive":
                rows.sort(key=lambda row: str(row.get("arrive_date") or ""), reverse=True)
        total = len(rows)
        start = (query.page - 1) * query.page_size
        rows = rows[start:start + query.page_size]
        if group == "invite_initiated":
            rows = [{key: value for key, value in row.items() if key != "records"} for row in rows]
        elif query.arrival_view != "date_group":
            rows = [_small_customer(row) for row in rows]
    else:
        total = result["total"]
    if query.mobile_detail_key and group == "invite_initiated":
        found = next((item for item in chosen_inviters if item["key"] == query.mobile_detail_key), None)
        records = found.get("records") or [] if found else []
        start = (query.page - 1) * query.page_size
        mobile["detail_records"] = records[start:start + query.page_size]
        mobile["detail_total"] = len(records)
    return {**result, "breakdown": compact_breakdown(breakdown), "items": rows, "total": total,
            "page": query.page, "total_pages": max(1, ceil(total / query.page_size)), "mobile": mobile}


def invitation_records(row):
    """兼容旧统计缓存；新数据含该区间全部邀约状态。"""
    return row.get("invite_visits", row.get("arrival_records", [])) or []


def invitation_customer(row):
    records = invitation_records(row)
    if not records:
        return None
    first = min(records, key=lambda record: (record.get("arrive_date", ""), record.get("arrive_time", "")))
    return {**row, **{key: value for key, value in first.items() if key != "id"}}
