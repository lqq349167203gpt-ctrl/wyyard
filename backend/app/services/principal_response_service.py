"""组织统计响应裁剪：完整统计留在缓存，明细排序后只复制当前页。"""

from datetime import datetime
from math import ceil
from zoneinfo import ZoneInfo

from app.services.principal_mobile_service import (
    _sort_value,
    invitation_customer,
    invitation_records,
    selected_customers,
    traffic_quick_filter,
)


def sort_rows(rows: list[dict], field: str, order: str) -> list[dict]:
    """列表与导出共用整批排序，数字按数值、中文按已有拼音规则排序。"""
    if not field:
        return rows
    from app.services.principal_service import _collate

    status_order = {"cancelled": 0, "no_show": 1, "arrived": 2}

    def value(row):
        if field == "status_label":
            return status_order.get(row.get("status"), 99)
        item = _sort_value(row, field)
        return _collate(item) if isinstance(item, str) else item

    return sorted(rows, key=value, reverse=order == "desc")


def _participation_rows(breakdown: dict, query) -> list[dict]:
    """从已授权的组织成员中筛选逐场参与记录，整批排序后再分页。"""
    selected = {}
    for pick in query.detail_picks or query.breakdown:
        prefix, _, value = pick.partition(":")
        selected.setdefault(prefix, set()).add(value)
    rows = []
    for member in breakdown.get("participation", {}).get("members", []):
        if selected.get("participation_person") and member["id"] not in selected["participation_person"]:
            continue
        records = [record for record in member["activities"]
                   if (not selected.get("participation_type") or record["activity_type"] in selected["participation_type"])
                   and (not selected.get("participation_course") or record["course_key"] in selected["participation_course"])]
        if not records:
            continue
        owner_count = sum(record["role"] == "案主" for record in records)
        rows.append({"id": member["id"], "name": member["name"], "count": len(records),
                     "owner_count": owner_count, "participant_count": len(records) - owner_count,
                     "activities": [{"date": record["date"], "name": record["name"], "type": record["type"],
                                     "subtype": record.get("subtype", ""), "role": record["role"],
                                     "teachers": record.get("teachers", "")} for record in records]})
    return rows


def _arrival_date_groups(customers: list[dict]) -> list[dict]:
    """按预计到店日期归组，含已到店、未到店和已取消。分页按天切，同一天不会拆到两页。"""
    from app.services.principal_service import _collate

    grouped: dict[str, list[dict]] = {}
    for row in customers:
        records = row.get("invite_visits")
        if records is None:
            records = row.get("arrival_records") or []
        for record in records:
            day = record.get("arrive_date") or ""
            if not day:
                continue
            grouped.setdefault(day, []).append({
                "id": record.get("id") or "",
                "customer_id": row.get("id") or "",
                "name": row.get("name") or "",
                "arrive_time": record.get("arrive_time") or "",
                "arrive_inviter": record.get("arrive_inviter") or "",
                "needs": record.get("needs") or "",
                "same_day_activities": record.get("same_day_activities") or "",
                "same_day_deal_text": record.get("same_day_deal_text") or "",
                "status": record.get("status") or "arrived",
                "status_label": record.get("status_label") or "已到店",
            })
    rows = []
    for day in sorted(grouped, reverse=True):
        records = sorted(grouped[day], key=lambda item: (
            not item["arrive_time"], item["arrive_time"], _collate(item["name"]), item["id"]))
        rows.append({"id": day, "date": day, "count": len(records), "records": records})
    return rows


def detail_page(breakdown: dict, query) -> dict:
    if query.overview_detail == "invite_records":
        rows = invite_record_rows(breakdown, query, query.detail_picks or query.breakdown)
    elif query.overview_detail == "participation":
        rows = _participation_rows(breakdown, query)
    elif query.overview_detail == "traffic":
        customers = selected_customers(breakdown, query.detail_picks)
        rows = traffic_quick_filter(customers, query.detail_quick_filter)
    elif query.overview_detail == "invite_arrivals":
        customers = selected_customers(breakdown, query.detail_picks, source="invite_traffic")
        if query.arrival_view == "date_group":
            rows = _arrival_date_groups(customers)
        else:
            customers = [value for row in customers if (value := invitation_customer(row))]
            rows = ([{**row, **record, "id": row["id"], "arrival_id": record["id"]}
                     for row in customers for record in invitation_records(row)]
                    if query.arrival_view == "date" else customers)
    else:
        group = next((group for group in breakdown.get("invite_inviters", [])
                      if group["key"] == query.overview_detail_key), None)
        rows = group.get("records", []) if group else []
    if query.overview_detail == "participation":
        from app.services.principal_service import _collate

        rows = sorted(rows, key=lambda row: (-row["count"], _collate(row["name"]), row["id"]))
    elif query.detail_sort_by:
        rows = sort_rows(rows, query.detail_sort_by, query.detail_sort_order)
    elif query.overview_detail == "invite_arrivals" and query.arrival_view != "date_group":
        from app.services.principal_service import _collate

        rows = sorted(rows, key=lambda row: _collate(row.get("name", "")))
        rows.sort(key=lambda row: row.get("arrive_date", ""), reverse=True)
    # 不排序的引流列表和发起邀约沿用分析结果的既定顺序。
    total = len(rows)
    pages = max(1, ceil(total / query.page_size))
    page = min(query.page, pages)
    selected = rows[(page - 1) * query.page_size:page * query.page_size]
    hidden = {"arrival_records", "invite_visits"}
    return {"items": [{key: value for key, value in row.items() if key not in hidden} for row in selected],
            "total": total, "page": page, "page_size": query.page_size, "total_pages": pages}


def invite_record_rows(breakdown: dict, query, picks: list[str]) -> list[dict]:
    """同一列表按发起或预约日期选择记录，再按客户合并或逐次显示。"""
    initiated = query.invite_view == "initiated"
    inviters = {pick.partition(":")[2] for pick in picks if pick.startswith("inviter:")}
    customer_picks = [pick for pick in picks if not pick.startswith("inviter:")]
    customers = selected_customers(breakdown, customer_picks, source="invite_traffic")
    if initiated:
        customer_ids = {row["id"] for row in customers}
        source = (
            {**record, "arrive_date": record.get("visit_date", "")}
            for group in breakdown.get("invite_inviters", ())
            if not inviters or group["key"] in inviters
            for record in group.get("records", ())
            if not customer_picks or record.get("customer_id") in customer_ids
        )
    else:
        source = (
            {**customer, **record, "customer_id": customer["id"]}
            for customer in customers
            for record in invitation_records(customer)
            if not inviters or (record.get("arrive_inviter") or "未配置") in inviters
        )
    today = datetime.now(ZoneInfo("Asia/Shanghai")).date().isoformat()
    status_labels = {"cancelled": "已取消", "arrived": "已到店", "no_show": "未到店", "scheduled": "待到店"}
    records = []
    for record in source:
        status = record.get("status") or "arrived"
        if status == "no_show" and record.get("arrive_date", "") > today:
            status = "scheduled"
        records.append({
            **{key: value for key, value in record.items() if key not in {"invite_visits", "arrival_records"}},
            "status": status,
            "status_label": status_labels.get(status, record.get("status_label", "")),
            "invite_count": 1,
            "cancel_count": int(status == "cancelled"),
            "arrive_count": int(status == "arrived"),
            "no_show_count": int(status == "no_show"),
        })
    date_key = "date" if initiated else "arrive_date"
    records.sort(key=lambda row: (row.get(date_key, ""), row.get("arrive_time", ""), row.get("id", "")), reverse=True)
    if query.arrival_view != "customer":
        return records
    grouped = {}
    for record in records:
        customer_id = record["customer_id"]
        if customer_id not in grouped:
            grouped[customer_id] = {**record, "id": customer_id}
            continue
        row = grouped[customer_id]
        for key in ("invite_count", "cancel_count", "arrive_count", "no_show_count"):
            row[key] += record[key]
    return list(grouped.values())


def customer_age_stats(breakdown: dict, query, group: str) -> dict:
    from app.services import visit_service

    start = query.date_from.isoformat() if query.date_from else "0001-01-01"
    picks = query.detail_picks or query.breakdown
    records = {}
    if group == "invite":
        for key, view in (("initiated", "initiated"), ("booking", "arrive")):
            record_query = query.model_copy(update={"invite_view": view, "arrival_view": "date"})
            records[key] = invite_record_rows(breakdown, record_query, picks)
    else:
        records["participation"] = [
            {"customer_id": member["id"], "date": activity["date"]}
            for member in _participation_rows(breakdown, query)
            for activity in member["activities"]
        ]

    first_arrivals = visit_service.first_arrival_dates({row["customer_id"] for rows in records.values() for row in rows})

    def summarize(rows):
        times = {"new": 0, "old": 0, "unknown": 0}
        people = {"new": 0, "old": 0, "unknown": 0}
        for row in rows:
            first = first_arrivals.get(row["customer_id"])
            day = row.get("age_date") or row.get("date")
            times["unknown" if not day else "old" if first and first < day else "new"] += 1
        for customer_id in {row["customer_id"] for row in rows}:
            first = first_arrivals.get(customer_id)
            people["old" if first and first < start else "new"] += 1
        return people, times

    response = {}
    for key, rows in records.items():
        people, times = summarize(rows)
        response[key] = {"people": people, "times": times}
        if key != "participation":
            cancel_people, cancel_times = summarize([row for row in rows if row["status"] == "cancelled"])
            response[key].update(cancel_people=cancel_people, cancel_times=cancel_times)
    return response
