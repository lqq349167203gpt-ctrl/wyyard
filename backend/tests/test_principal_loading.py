"""组织统计的排队、按需明细和旧端兼容回归。"""

import asyncio
import threading
from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy
from types import SimpleNamespace as NS

import pytest
from fastapi import HTTPException
from pydantic import ValidationError

from app.middleware.course_deduction_consistency import CourseDeductionConsistencyMiddleware
from app.models.principal import PrincipalQuery
from app.services import principal_query_cache as cache
from app.services.principal_mobile_service import compact_breakdown, overview_metrics
from app.services.principal_response_service import detail_page
from app.services.principal_service import _ordered_activity_names


def test_principal_reads_bypass_busy_write_lock_but_course_writes_still_wait(monkeypatch):
    from app.services import project_deduction_service

    monkeypatch.setattr(project_deduction_service, "list_deductions", lambda: [])

    async def scenario():
        entered = []

        async def app(scope, receive, send):
            entered.append(scope["path"])

        middleware = CourseDeductionConsistencyMiddleware(app)
        await middleware.lock.acquire()
        write = asyncio.create_task(middleware({"type": "http", "method": "PATCH", "path": "/api/class-records/1"}, None, None))
        try:
            for path in ("/api/principal/query", "/api/principal/export"):
                await asyncio.wait_for(middleware({"type": "http", "method": "POST", "path": path}, None, None), timeout=0.2)
            assert entered == ["/api/principal/query", "/api/principal/export"]
            assert not write.done()
        finally:
            middleware.lock.release()
            await asyncio.wait_for(write, timeout=0.2)
        assert entered[-1] == "/api/class-records/1"

    asyncio.run(scenario())


def result_fixture():
    people = [{"id": f"c{i}", "name": f"客户{i}", "deals": i, "referrer": "老师甲",
               "arrive_count": 1, "identity": "体验会员", "tags": ["关注"],
               "visit_purpose": "长正文" * 100,
               "arrival_records": [{"id": f"v{i}", "arrive_date": "2026-09-01", "needs": "到店需求"},
                                   {"id": f"v{i}-2", "arrive_date": "2026-09-02", "needs": "第二次需求"}]}
              for i in range(25)]
    records = [{"id": f"v{i}", "customer_id": f"c{i % 5}", "date": "2026-09-01", "deals": i,
                "visit_purpose": "邀约隐私正文"} for i in range(25)]
    return {"items": [], "total": 0, "summary": {"引流人数": 25}, "breakdown": {
        "traffic": [{"key": "老师甲", "label": "老师甲", "count": 25, "customers": people}],
        "invite_inviters": [{"key": "老师乙", "label": "老师乙", "count": 5, "initiated_count": 25, "records": records}],
        "traffic_profile_fields": ["visit_purpose"],
    }}


def test_compact_summary_omits_unopened_details_and_preserves_unique_people():
    full = result_fixture()
    before = deepcopy(full)
    compact = compact_breakdown(full["breakdown"])
    assert compact["traffic"][0]["count"] == 25
    assert compact["traffic_profile_fields"] == ["visit_purpose"]
    assert "customers" not in compact["traffic"][0]
    assert "customer_ids" not in compact["invite_inviters"][0]
    metrics = overview_metrics(full["breakdown"], [])
    assert metrics["traffic_count"] == 25
    assert metrics["traffic_deals"] == sum(range(25))
    assert metrics["initiated_people"] == 5
    assert "records" not in compact["invite_inviters"][0]
    assert full == before


def test_traffic_page_sorts_all_rows_and_preserves_authorized_profile_fields():
    query = PrincipalQuery(overview_detail="traffic", detail_picks=["traffic:老师甲", "tag:关注"],
                           detail_sort_by="deals", detail_sort_order="desc", page=2, page_size=10)
    result = detail_page(result_fixture()["breakdown"], query)
    assert result["total"] == 25 and result["total_pages"] == 3
    assert [row["deals"] for row in result["items"]] == list(range(14, 4, -1))
    assert result["items"][0]["visit_purpose"] == "长正文" * 100
    assert "arrival_records" not in result["items"][0]
    query.detail_picks = ["traffic:不可见老师"]
    assert detail_page(result_fixture()["breakdown"], query)["total"] == 0


def test_arrival_pages_keep_each_visit_and_customer_modes_distinct():
    full = result_fixture()["breakdown"]
    query = PrincipalQuery(overview_detail="invite_arrivals", arrival_view="date", page=3, page_size=20)
    result = detail_page(full, query)
    assert result["total"] == 50 and len(result["items"]) == 10
    assert result["items"][0]["arrival_id"].startswith("v")
    assert result["items"][0]["id"].startswith("c")
    query.arrival_view = "customer"
    result = detail_page(full, query)
    assert result["total"] == 25 and result["page"] == 2


def test_same_day_activities_are_ordered_by_start_time():
    assert _ordered_activity_names([
        ("19:00", "能量结"),
        ("", "未排时间"),
        ("09:30", "读书会"),
        ("14:00", "觉醒游戏"),
        ("09:30", "读书会"),
    ]) == ["读书会", "觉醒游戏", "能量结", "未排时间"]


def test_arrival_date_groups_page_by_day_without_splitting_visits():
    query = PrincipalQuery(overview_detail="invite_arrivals", arrival_view="date_group", page_size=1)
    result = detail_page(result_fixture()["breakdown"], query)
    assert result["total"] == 2 and result["total_pages"] == 2
    assert result["items"][0]["date"] == "2026-09-02"
    assert result["items"][0]["count"] == 25
    assert {record["id"] for record in result["items"][0]["records"]} == {f"v{i}-2" for i in range(25)}
    assert result["items"][0]["records"][0]["needs"] == "第二次需求"
    assert result["items"][0]["records"][0]["status_label"] == "已到店"
    assert "visit_purpose" not in result["items"][0]["records"][0]
    assert "arrival_records" not in result["items"][0]
    query.page = 2
    second = detail_page(result_fixture()["breakdown"], query)
    assert second["items"][0]["date"] == "2026-09-01"


def test_arrival_date_groups_keep_cancelled_and_no_show_on_the_same_day():
    customers = [
        {"id": "c1", "name": "甲", "invite_visits": [
            {"id": "a", "arrive_date": "2026-09-01", "arrive_time": "10:00", "arrive_inviter": "老师", "needs": "看看", "same_day_activities": "读书会", "same_day_deal_text": "会员卡 · 年卡", "status": "arrived", "status_label": "已到店"},
            {"id": "b", "arrive_date": "2026-09-01", "arrive_inviter": "老师", "status": "no_show", "status_label": "未到店"},
            {"id": "c", "arrive_date": "2026-09-01", "status": "cancelled", "status_label": "已取消"},
        ]},
        {"id": "c2", "name": "乙", "arrive_count": 0, "invite_visits": [
            {"id": "d", "arrive_date": "2026-09-02", "status": "cancelled", "status_label": "已取消"},
        ]},
    ]
    result = detail_page({"traffic": [{"key": "老师", "label": "老师", "customers": customers}]},
                         PrincipalQuery(overview_detail="invite_arrivals", arrival_view="date_group"))
    assert [row["date"] for row in result["items"]] == ["2026-09-02", "2026-09-01"]
    assert [record["status_label"] for record in result["items"][1]["records"]] == ["已到店", "未到店", "已取消"]
    assert result["items"][1]["records"][0]["same_day_activities"] == "读书会"
    assert result["items"][1]["records"][0]["same_day_deal_text"] == "会员卡 · 年卡"
    assert "invite_visits" not in result["items"][0]


def test_inviter_details_only_read_requested_person_and_sort_before_page():
    query = PrincipalQuery(overview_detail="invite_initiated", overview_detail_key="老师乙",
                           detail_sort_by="deals", detail_sort_order="desc", page=2, page_size=10)
    result = detail_page(result_fixture()["breakdown"], query)
    assert result["total"] == 25
    assert [row["deals"] for row in result["items"]] == list(range(14, 4, -1))
    query.overview_detail_key = "其他人"
    assert detail_page(result_fixture()["breakdown"], query)["total"] == 0


def test_invite_record_views_use_their_own_dates_and_group_before_pagination():
    from app.services.principal_response_service import invite_record_rows

    november = "2026-11-09"
    december = "2026-12-10"
    breakdown = {
        "invite_traffic": [{
            "key": "甲", "label": "甲", "customers": [
                {"id": "c1", "name": "同名", "inviters": ["接待甲", "接待乙"],
                 "cancel_count": 1, "arrive_count": 1, "invite_visits": [
                     {"id": "r1", "arrive_date": november, "arrive_inviter": "接待甲", "status": "arrived"},
                     {"id": "r2", "arrive_date": november, "arrive_inviter": "接待乙", "status": "cancelled"},
                 ]},
                {"id": "c2", "name": "同名", "inviters": ["接待甲"], "no_show_count": 1,
                 "invite_visits": [{"id": "r3", "arrive_date": november, "arrive_inviter": "接待甲", "status": "no_show"}]},
            ],
        }],
        "invite_inviters": [{"key": "接待甲", "label": "接待甲", "initiated_count": 1, "records": [
            {"id": "r4", "customer_id": "c1", "name": "同名", "date": november, "visit_date": december,
             "arrive_inviter": "接待甲", "status": "no_show"},
        ]}],
    }
    bookings = PrincipalQuery(overview_detail="invite_records", arrival_view="date", page_size=1)
    assert detail_page(breakdown, bookings)["total"] == 3
    initiated = bookings.model_copy(update={"invite_view": "initiated"})
    assert [(row["id"], row["arrive_date"]) for row in invite_record_rows(breakdown, initiated, [])] == [("r4", december)]
    people = bookings.model_copy(update={"arrival_view": "customer", "detail_sort_by": "invite_count", "detail_sort_order": "desc"})
    grouped = detail_page(breakdown, people)
    assert grouped["total"] == 2
    assert (grouped["items"][0]["customer_id"], grouped["items"][0]["invite_count"], grouped["items"][0]["cancel_count"]) == ("c1", 2, 1)
    filtered = bookings.model_copy(update={"detail_picks": ["inviter:接待乙"]})
    assert [row["id"] for row in detail_page(breakdown, filtered)["items"]] == ["r2"]
    assert overview_metrics(breakdown, [])["booking"] == {"people": 2, "times": 3, "cancel_people": 1, "cancel_times": 1}
    assert overview_metrics(breakdown, ["inviter:接待乙"])["booking"] == {"people": 1, "times": 1, "cancel_people": 1, "cancel_times": 1}


def test_customer_age_splits_each_record_at_creation_but_people_at_period_start(monkeypatch):
    from app.services import visit_service
    from app.services.principal_response_service import customer_age_stats

    monkeypatch.setattr(visit_service, "first_arrival_dates", lambda _: {"c1": "2026-11-04"})
    breakdown = {
        "invite_traffic": [{"key": "甲", "label": "甲", "customers": [
            {"id": "c1", "name": "客户", "invite_visits": [
                {"id": "v1", "arrive_date": "2026-11-11", "date": "2026-11-04", "status": "arrived"},
                {"id": "v2", "arrive_date": "2026-11-12", "date": "2026-11-04", "age_date": "2026-11-05", "status": "cancelled"},
            ]},
        ]}],
        "invite_inviters": [{"key": "甲", "label": "甲", "records": [
            {"id": "v1", "customer_id": "c1", "date": "2026-11-04", "status": "arrived"},
            {"id": "v2", "customer_id": "c1", "date": "2026-11-04", "age_date": "2026-11-05", "status": "cancelled"},
        ]}],
        "participation": {"members": [{"id": "c1", "name": "客户", "activities": [
            {"date": day, "name": "活动", "type": "活动", "role": role}
            for day, role in (("2026-11-04", "案主"), ("2026-11-05", "参与者"))
        ]}]},
    }
    query = PrincipalQuery(date_from="2026-11-01", date_to="2026-11-30")
    expected = {"people": {"new": 1, "old": 0, "unknown": 0}, "times": {"new": 1, "old": 1, "unknown": 0}}
    invites = customer_age_stats(breakdown, query, "invite")
    for metrics in invites.values():
        assert {key: metrics[key] for key in expected} == expected
        assert metrics["cancel_people"] == {"new": 1, "old": 0, "unknown": 0}
        assert metrics["cancel_times"] == {"new": 0, "old": 1, "unknown": 0}
    assert customer_age_stats(breakdown, query, "participation") == {"participation": expected}


@pytest.fixture
def cached_analysis(monkeypatch):
    cache._entries.clear()
    calls = []
    monkeypatch.setattr(cache, "data_revision", lambda: 0)
    monkeypatch.setattr(cache.position_edit_permission_service, "get_permissions", lambda _: {"scope": "all"})

    def analyze(*args, **kwargs):
        calls.append(True)
        return result_fixture()

    monkeypatch.setattr(cache.principal_service, "analyze", analyze)
    yield calls
    cache._entries.clear()


def request():
    return NS(state=NS(user_id="account", user_owner="老师甲", user_role="超级管理员"))


def test_compact_overview_can_include_the_same_authorized_first_traffic_page(cached_analysis):
    query = PrincipalQuery(compact_overview=True, page_size=10)
    result = cache.query_result(request(), query, first_traffic_page=True)
    expected = cache.query_result(request(), query.model_copy(update={"overview_detail": "traffic"}))
    assert result["first_traffic_page"] == expected["overview_detail"]
    assert len(result["first_traffic_page"]["items"]) == 10
    assert len(cached_analysis) == 1
    assert "first_traffic_page" not in cache.query_result(request(), query)


def test_combined_traffic_view_keeps_pc_totals_and_first_page(cached_analysis):
    page = cache.query_result(request(), PrincipalQuery(mobile_group="traffic", page_size=10))
    overview = cache.query_result(request(), PrincipalQuery(compact_overview=True, page_size=10), first_traffic_page=True)
    details = overview["first_traffic_page"]
    assert page["mobile"] == overview["overview_metrics"]
    assert page["breakdown"] == overview["breakdown"]
    assert (page["page"], page["total"], page["total_pages"]) == (details["page"], details["total"], details["total_pages"])
    assert [row["id"] for row in page["items"]] == [row["id"] for row in details["items"]]
    assert page["items"][0]["tags"] == "关注"
    assert "arrival_records" not in page["items"][0]


def test_summary_and_detail_pages_reuse_analysis_without_changing_legacy_or_mobile(cached_analysis):
    compact = cache.query_result(request(), PrincipalQuery(compact_overview=True))
    assert "records" not in compact["breakdown"]["invite_inviters"][0]
    detail = cache.query_result(request(), PrincipalQuery(overview_detail="traffic", page=2, page_size=20))
    assert len(detail["overview_detail"]["items"]) == 5
    assert set(detail) == {"overview_detail"}
    legacy = cache.query_result(request(), PrincipalQuery())
    assert len(legacy["breakdown"]["invite_inviters"][0]["records"]) == 25
    assert len(cached_analysis) == 1
    filtered = cache.query_result(request(), PrincipalQuery(compact_overview=True, detail_picks=["traffic:其他老师"]))
    assert filtered["overview_metrics"]["traffic_count"] == 0
    assert len(cached_analysis) == 1
    mobile = cache.query_result(request(), PrincipalQuery(compact_overview=True, mobile_group="traffic"))
    assert mobile["total"] == 25 and len(mobile["items"]) == 20
    assert "customers" not in mobile["breakdown"]["traffic"][0]
    assert "arrival_records" not in mobile["items"][0]


def test_participation_summary_and_paged_details_share_analysis(cached_analysis, monkeypatch):
    def analyze(*args, **kwargs):
        cached_analysis.append(True)
        result = result_fixture()
        result["breakdown"]["participation"] = {"totals": {"count": 6}, "members": [
            {"id": f"m{count}", "name": f"成员{count}", "activities": [
                {"name": "读书会", "date": "2026-01-10", "role": "参与者", "type": "沙龙活动",
                 "activity_type": "class", "course_key": "读书会｜甲"} for _ in range(count)
            ]} for count in (1, 3, 2)
        ]}
        return result

    monkeypatch.setattr(cache.principal_service, "analyze", analyze)
    compact = cache.query_result(request(), PrincipalQuery(compact_overview=True))
    assert "members" not in compact["breakdown"]["participation"]
    detail = cache.query_result(request(), PrincipalQuery(overview_detail="participation", page_size=1))
    assert set(detail) == {"overview_detail"}
    assert detail["overview_detail"]["items"][0]["id"] == "m3"
    second = cache.query_result(request(), PrincipalQuery(overview_detail="participation", page=2, page_size=1))
    assert second["overview_detail"]["items"][0]["id"] == "m2"
    chosen = cache.query_result(request(), PrincipalQuery(overview_detail="participation", detail_picks=["participation_person:m1"]))
    assert chosen["overview_detail"]["total"] == 1
    assert len(cached_analysis) == 1


def test_concurrent_identical_queries_share_one_calculation(cached_analysis, monkeypatch):
    entered = threading.Event()
    release = threading.Event()

    def slow_analyze(*args, **kwargs):
        cached_analysis.append(True)
        entered.set()
        assert release.wait(timeout=2)
        return result_fixture()

    monkeypatch.setattr(cache.principal_service, "analyze", slow_analyze)
    with ThreadPoolExecutor(max_workers=2) as executor:
        first = executor.submit(cache.query_result, request(), PrincipalQuery(compact_overview=True))
        assert entered.wait(timeout=2)
        second = executor.submit(cache.query_result, request(), PrincipalQuery(overview_detail="traffic"))
        release.set()
        assert first.result(timeout=2)["summary"]["引流人数"] == 25
        assert second.result(timeout=2)["overview_detail"]["total"] == 25
    assert len(cached_analysis) == 1 and not cache._inflight


def test_busy_statistics_rejects_new_analysis_then_allows_retry(cached_analysis, monkeypatch):
    entered = threading.Event()
    release = threading.Event()
    monkeypatch.setattr(cache, "_MAX_INFLIGHT", 1)

    def slow_analyze(*args, **kwargs):
        entered.set()
        assert release.wait(timeout=2)
        return result_fixture()

    monkeypatch.setattr(cache.principal_service, "analyze", slow_analyze)
    with ThreadPoolExecutor(max_workers=1) as executor:
        first = executor.submit(cache.query_result, request(), PrincipalQuery())
        assert entered.wait(timeout=2)
        other = PrincipalQuery(date_from="2026-11-01")
        try:
            with pytest.raises(HTTPException) as busy:
                cache.query_result(request(), other)
            assert busy.value.status_code == 503
        finally:
            release.set()
        assert first.result(timeout=2)["summary"]["引流人数"] == 25
    assert cache.query_result(request(), other)["summary"]["引流人数"] == 25


def test_invalid_detail_and_mobile_modes_are_rejected():
    with pytest.raises(ValidationError, match="按需明细"):
        PrincipalQuery(overview_detail="traffic", tab="conversion")
    with pytest.raises(ValidationError, match="按需明细"):
        PrincipalQuery(overview_detail="traffic", mobile_group="traffic")


def test_export_keeps_all_rows_and_matches_numeric_detail_sort(client, monkeypatch):
    import io

    from openpyxl import load_workbook

    monkeypatch.setattr(cache.principal_service, "analyze", lambda *_args, **_kwargs: result_fixture())
    response = client.post("/api/principal/export", json={
        "export_view": "traffic", "sort_by": "deals", "sort_order": "desc", "page_size": 10,
    })
    assert response.status_code == 200
    sheet = load_workbook(io.BytesIO(response.content)).active
    header = next(row for row in range(1, sheet.max_row + 1) if sheet.cell(row, 1).value == "昵称")
    assert sheet.max_row == header + 25
    assert sheet.cell(header + 1, 1).value == "客户24" and sheet.cell(header + 25, 1).value == "客户0"


def test_shared_metrics_preserve_customer_filtering_rates_and_deduplication():
    full = result_fixture()["breakdown"]
    people = full["traffic"][0]["customers"]
    full["traffic_upsell_levels"] = [{"key": "trial", "label": "体验"}, {"key": "upgrade", "label": "升单"}]
    people[0].update(deals=1, upsell_levels=[{"key": "trial"}], products=[{"key": "membership", "label": "会员卡", "count": 1}],
                     cancel_count=1, no_show_count=2, arrive_count=3, invite_count=5)
    people[1].update(deals=2, is_upsell=True, upsell_levels=[{"key": "trial"}, {"key": "upgrade"}],
                     products=[{"key": "membership", "label": "会员卡", "count": 2}])
    full["invite_inviters"].append({"key": "老师丙", "initiated_count": 1, "records": [{"customer_id": "c0"}]})
    compact = compact_breakdown(full)
    assert compact["traffic"][0]["trial_count"] == 1
    assert compact["traffic"][0]["upsell_count"] == 1
    metrics = overview_metrics(full, ["traffic:老师甲", "tag:关注", "upsell:trial"])
    assert metrics["traffic_count"] == 1
    assert metrics["traffic_products"] == [{"key": "membership", "label": "会员卡", "count": 1}]
    assert metrics["invite"]["invited_count"] == {"times": 6, "people": 1}
    assert overview_metrics(full, [])["initiated_people"] == 5  # 多位邀约人邀约同一客户仍只记一人
    assert overview_metrics(full, ["inviter:老师丙"])["initiated_people"] == 1


def test_referral_funnel_counts_next_month_invites_excludes_cancelled_from_effective_and_filters():
    from datetime import date
    from types import SimpleNamespace

    from app.services.principal_mobile_service import traffic_quick_filter
    from app.services.principal_service import _referral_visit_stats

    visits = [
        SimpleNamespace(customer_id="c0", visit_date="2026-12-05", cancelled=False, arrived=False),
        SimpleNamespace(customer_id="c0", visit_date="2026-12-06", cancelled=False, arrived=False),
        SimpleNamespace(customer_id="c1", visit_date="2026-11-18", cancelled=True, arrived=False),
        SimpleNamespace(customer_id="c1", visit_date="2026-12-18", cancelled=True, arrived=False),
        SimpleNamespace(customer_id="c2", visit_date="2026-11-10", cancelled=False, arrived=True),
        SimpleNamespace(customer_id="c2", visit_date="2026-11-20", cancelled=False, arrived=True),
        SimpleNamespace(customer_id="c2", visit_date="2027-01-20", cancelled=False, arrived=False),
        SimpleNamespace(customer_id="c3", visit_date="2026-10-28", cancelled=False, arrived=True),
    ]
    stats = _referral_visit_stats(visits, "2026-11-01", date(2026, 11, 30))
    assert stats["c0"] == {"invited": 2, "effective_invited": 2, "arrived": 0, "cancelled": 0, "next_month": 2}
    assert stats["c1"] == {"invited": 2, "effective_invited": 0, "arrived": 0, "cancelled": 2, "next_month": 0}
    assert stats["c2"] == {"invited": 3, "effective_invited": 3, "arrived": 2, "cancelled": 0, "next_month": 0}
    assert "c3" not in stats
    assert _referral_visit_stats(visits, "2026-12-01", date(2026, 12, 31))["c2"]["next_month"] == 1

    customers = [
        {"id": "c0", "name": "客户0", "referrer": "老师甲",
         "upsell_levels": [{"key": "experience"}]},
        {"id": "c1", "name": "客户1", "referrer": "老师甲",
         "upsell_levels": [{"key": "conversion"}, {"key": "upsell"}]},
        {"id": "c2", "name": "客户2", "referrer": "老师甲",
         "upsell_levels": [{"key": "experience"}, {"key": "conversion"}, {"key": "upsell"}, {"key": "repurchase"}]},
        {"id": "c3", "name": "客户3", "referrer": "老师甲",
         "upsell_levels": []},
    ]
    for row in customers:
        row.update({f"referral_{key}_count": value for key, value in stats.get(row["id"], {}).items()})
    breakdown = {"purchase_rules_configured": True, "traffic": [{"key": "老师甲", "label": "老师甲", "count": 4, "customers": customers}]}
    funnel = overview_metrics(breakdown, [])["traffic_funnel"]
    assert funnel == {
        "invited": 3, "effective_invited": 2, "arrived": 1, "cancelled": 1, "next_month": 1,
        "experience": 2, "conversion": 2, "upsell": 2, "repurchase": 1,
    }
    assert [row["id"] for row in traffic_quick_filter(customers, "referral_invited")] == ["c0", "c1", "c2"]
    assert [row["id"] for row in traffic_quick_filter(customers, "referral_arrived")] == ["c2"]
    assert [row["id"] for row in traffic_quick_filter(customers, "stage:repurchase")] == ["c2"]


@pytest.mark.parametrize("options", [
    {}, {"invite_view": "initiated"}, {"course_view": "participant"}, {"course_view": "teacher_follow_up"},
    {"tab": "orders", "include_overview": True}, {"tab": "orders", "list_view": "customer", "include_overview": True},
    {"tab": "courses"}, {"tab": "courses", "course_view": "participant"},
    {"tab": "courses", "course_view": "teacher_follow_up"}, {"tab": "conversion"},
])
def test_each_tab_compaction_keeps_rows_totals_and_summaries(client, options):
    legacy = client.post("/api/principal/query", json=options)
    compact = client.post("/api/principal/query", json={**options, "compact_overview": True})
    assert legacy.status_code == compact.status_code == 200
    before, after = legacy.json(), compact.json()
    for key in ("items", "total", "summary", "list_summary", "columns", "page", "total_pages"):
        assert after.get(key) == before.get(key), (options, key)
    assert after["overview_metrics"] == overview_metrics(before.get("breakdown") or {}, [])
    for group in after["breakdown"].get("traffic", []):
        assert "customers" not in group
    for group in after["breakdown"].get("invite_inviters", []):
        assert "records" not in group


def test_pc_export_applies_same_picks_and_quick_filter_as_detail(client, monkeypatch):
    import io

    from openpyxl import load_workbook

    full = result_fixture()
    monkeypatch.setattr(cache.principal_service, "analyze", lambda *_args, **_kwargs: full)
    query = PrincipalQuery(overview_detail="traffic", detail_picks=["traffic:老师甲"], detail_quick_filter="deals",
                           detail_sort_by="deals", detail_sort_order="desc", page_size=100)
    detail = detail_page(full["breakdown"], query)
    response = client.post("/api/principal/export", json={
        "export_view": "traffic", "breakdown": query.detail_picks, "detail_quick_filter": "deals",
        "sort_by": "deals", "sort_order": "desc", "page_size": 10,
    })
    assert response.status_code == 200
    sheet = load_workbook(io.BytesIO(response.content)).active
    header = next(row for row in range(1, sheet.max_row + 1) if sheet.cell(row, 1).value == "昵称")
    assert [row[0] for row in sheet.iter_rows(min_row=header + 1, values_only=True)] == [row["name"] for row in detail["items"]]
