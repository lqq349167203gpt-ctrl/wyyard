"""个人经营范围：客户归属一致，各指标使用各自的日期口径。"""

from collections import OrderedDict, defaultdict
from datetime import date
from types import SimpleNamespace as NS

import pytest
from fastapi import HTTPException
from pydantic import ValidationError

from app.api import principal as api
from app.api import statistics
from app.models.operation_log import OperationLogCreate
from app.models.principal import PrincipalQuery
from app.services import course_service, course_type_service, operation_log_service, principal_query_cache
from app.services import principal_service as service
from app.services.principal_export_service import summary_rows
from app.services.principal_mobile_service import compact_breakdown, overview_metrics
from app.services.principal_response_service import detail_page
from app.services.principal_service import collect_data as collect_course_data


def person(cid, name, referrer="", referral_date=""):
    return NS(id=cid, nickname=name, name="", referrer=referrer, referral_date=referral_date)


def test_referrer_options_have_historical_clients_and_respect_own_scope():
    orgs = [NS(member_ids=["a"], referrer_mode="member")]
    people = {c.id: c for c in [person("a", "甲"), person("b", "乙"), person("empty", "无引流"),
                               person("old", "历史客户", "甲", "2025-01-01"), person("new", "本期客户", "乙", "2026-01-01"),
                               person("future", "未来客户", "无引流", "9999-01-01")]}
    assert {c["id"] for c in service.referrer_options(orgs, people)} == {"a", "b"}
    assert service.referrer_options(orgs, people, own_scope=True) == [{"id": "a", "name": "甲", "count": 1}]
    people["duplicate"] = person("duplicate", "甲")
    assert service.referrer_options(orgs, people, own_scope=True) == []


@pytest.fixture
def personal_data(monkeypatch):
    people = {c.id: c for c in [person("a", "引流甲"), person("b", "引流乙"),
                               person("old", "历史客户", "引流甲", "2025-12-01"),
                               person("new", "本期客户", "引流甲", "2026-01-01"),
                               person("other", "其他客户", "引流乙", "2026-01-01")]}
    orgs = [NS(id="org", name="俱乐部", member_ids=["a"], referrer_mode="member")]
    permissions = {"principal_scope": "all", "customer_access": {"transaction_access": "detail"}}
    events = [{"id": f"order-{cid}", "date": "2026-01-15", "customer_id": cid, "customer": people[cid].nickname,
               "organization_id": "org", "organization": "俱乐部", "kind": "purchase", "product": "membership",
               "subtype": "398会员", "label": "会员卡", "closers": ""} for cid in people]
    monkeypatch.setattr(service, "collect_data", lambda *_a, **_k: (orgs, permissions, events, []))
    monkeypatch.setattr(service, "scope", lambda _: (orgs, people, permissions))
    monkeypatch.setattr(service.customer_service, "list_customers", lambda: list(people.values()))
    monkeypatch.setattr(service.customer_access_service, "require_transaction_access", lambda *_a, **_k: None)
    visits = [NS(id=f"visit-{cid}", customer_id=cid, visit_date="2026-01-15", created_at="2026-01-14",
                 cancelled=False, arrived=True, referrer_handler="引流甲" if cid in {"new", "other"} else "邀约人") for cid in people]
    monkeypatch.setattr(service.visit_service, "list_basic_visits", lambda ids: [v for v in visits if v.customer_id in ids])
    monkeypatch.setattr(service.visit_service, "get_arrived_customer_ids_by_date", lambda: {"2026-01-15": set(people)})
    activity = NS(id="activity", date="2026-01-15", owner_id="old", participant_ids=["a", "new", "other"],
                  teacher_ids=[], withdrawn_participant_ids=[], is_deleted=False, description="", groups=[])
    monkeypatch.setattr(statistics, "COURSE_ACTIVITY_TYPES", (("gcs", "觉醒游戏", lambda: [activity]),))
    return NS(state=NS(user_id="test", user_role="超级管理员")), people, permissions


def query(**values):
    return PrincipalQuery(scope_type="person", referrer_id="a", date_from=date(2026, 1, 1), date_to=date(2026, 1, 31), **values)


def test_referral_rename_joins_history_for_person_and_org_without_duplicate_clients(personal_data, monkeypatch, client):
    request, people, _ = personal_data
    stored_logs = {}
    monkeypatch.setattr(operation_log_service, "_logs", {})
    monkeypatch.setattr(operation_log_service, "_nickname_changes", defaultdict(set))
    monkeypatch.setattr(operation_log_service, "_nickname_revision", 0)
    monkeypatch.setattr(operation_log_service, "save_item", lambda filename, item_id, item: stored_logs.__setitem__(item_id, item))
    monkeypatch.setattr(operation_log_service, "load_data", lambda filename: stored_logs)
    old_name = people["a"].nickname
    new_name = f"{old_name}新名"
    people["a"].nickname = new_name
    people["old"].referral_date = "2026-01-05"
    people["new"].referrers = [old_name, new_name]
    traffic_query = PrincipalQuery(organization_id="org", date_from=date(2026, 1, 1), date_to=date(2026, 1, 31),
                                   compact_overview=True)
    before = client.post("/api/principal/query", json=traffic_query.model_dump(mode="json"))
    assert before.status_code == 200
    assert before.json()["summary"]["引流人数"] == 1

    def log_rename(path):
        operation_log_service.create_log(OperationLogCreate(section="客户资料", content="修改昵称"), extra={
            "method": "PATCH", "path": path, "entity_id": "a",
            "before_data": {"id": "a", "nickname": old_name}, "after_data": {"nickname": new_name},
        })

    log_rename("/api/accounts/a")
    assert service.referral_nickname_aliases(people) == {}
    log_rename("/api/customers/a")
    after = client.post("/api/principal/query", json=traffic_query.model_dump(mode="json"))
    assert after.status_code == 200
    assert after.json()["summary"]["引流人数"] == 2  # 同一请求键在更名日志入库后失效

    operation_log_service._load()
    assert service.referral_nickname_aliases(people) == {old_name: new_name}
    metadata = api.metadata(request, lite=True)
    assert next(item for item in metadata["referrers"] if item["id"] == "a")["count"] == 2
    assert any(item["id"] == "a" and item["name"] == new_name for item in metadata["people"])
    for person_query in (query(), query(person_view="referral")):
        result = service.analyze(request, person_query)
        assert result["summary"]["引流人数"] == 2
        assert result["breakdown"]["traffic"][0]["label"] == new_name
        detail = detail_page(result["breakdown"], person_query.model_copy(update={
            "overview_detail": "traffic", "detail_picks": [f"traffic:{new_name}"],
        }))
        assert {row["id"] for row in detail["items"]} == {"old", "new"}
        assert {row["referrer"] for row in detail["items"]} == {new_name}
    monkeypatch.setattr(api, "audit", lambda *_args, **_kwargs: None)
    monkeypatch.setattr(api, "_xlsx_response", lambda _sheet, headers, rows, _filename, **_kwargs: [
        dict(zip(headers, row)) for row in rows
    ])
    exported = api.export(query(person_view="referral", export_view="traffic", breakdown=[f"traffic:{new_name}"]), request)
    assert {row["昵称"] for row in exported} == {"历史客户", "本期客户"}
    assert {row["引流人"] for row in exported} == {new_name}
    assert people["old"].referrer == old_name
    assert people["new"].referrers == [old_name, new_name]


def test_referral_aliases_do_not_merge_shared_or_reused_names(monkeypatch):
    people = {c.id: c for c in [
        person("a", "甲现在", ""), person("b", "乙现在", ""), person("other", "被重新使用的名字", ""),
    ]}
    people["other"].name = "甲早期"
    history = {"a": {"甲早期", "甲中期", "两人用过的名字", "被重新使用的名字"}, "b": {"两人用过的名字"}}
    monkeypatch.setattr(operation_log_service, "customer_nickname_history", lambda: history)
    assert service.referral_nickname_aliases(people) == {"甲早期": "甲现在", "甲中期": "甲现在"}


def test_person_stats_include_old_clients_but_exclude_referrer_and_others(personal_data):
    request, _, _ = personal_data
    result = service.analyze(request, query())
    assert result["summary"]["引流人数"] == 1
    assert result["summary"]["交易笔数"] == result["summary"]["活动参与次数"] == 2
    assert result["summary"]["活动案主次数"] == 0
    assert result["summary"]["活动参与者次数"] == 2
    assert result["summary"]["课程数"] == 0 and result["items"] == []
    breakdown = result["breakdown"]
    metrics = overview_metrics(breakdown, [])
    assert metrics["traffic_count"] == metrics["traffic_deals"] == 1
    assert metrics["invite"]["arrive_count"] == {"times": 2, "people": 2}
    assert metrics["initiated_times"] == metrics["initiated_people"] == 2
    assert metrics["booking"] == {"times": 2, "people": 2, "cancel_times": 0, "cancel_people": 0}
    invite_query = query(overview_detail="invite_records", arrival_view="date")
    assert {c["customer_id"] for c in detail_page(breakdown, invite_query)["items"]} == {"old", "new"}
    initiated_query = invite_query.model_copy(update={"invite_view": "initiated"})
    initiated = detail_page(breakdown, initiated_query)["items"]
    assert {c["customer_id"] for c in initiated} == {"new", "other"}
    assert {c["arrive_inviter"] for c in initiated} == {"引流甲"}
    assert [c["id"] for c in breakdown["traffic"][0]["customers"]] == ["new"]
    assert breakdown["traffic"][0]["products"][0]["count"] == 1
    assert {c["id"] for c in detail_page(breakdown, query(overview_detail="invite_arrivals"))["items"]} == {"old", "new"}
    assert {c["id"] for c in detail_page(breakdown, query(overview_detail="participation"))["items"]} == {"new", "other"}
    assert {c["customer_id"] for c in service.analyze(request, query(tab="orders"))["items"]} == {"old", "new"}
    compact = compact_breakdown(breakdown)
    assert "customers" not in compact["invite_traffic"][0] and "members" not in compact["participation"]


def test_no_new_referrals_still_has_invites_activities_and_deals(personal_data):
    request, people, _ = personal_data
    people["new"].referral_date = "2025-12-02"
    result = service.analyze(request, query())
    assert result["summary"]["引流人数"] == 0
    assert result["summary"]["交易笔数"] == result["summary"]["活动参与次数"] == 2
    assert result["breakdown"]["traffic"] == []
    assert overview_metrics(result["breakdown"], ["traffic:引流甲"])["invite"]["arrive_count"] == {"times": 2, "people": 2}
    assert detail_page(result["breakdown"], query(overview_detail="invite_arrivals"))["total"] == 2


def test_shared_referral_belongs_to_both_people_but_organization_counts_customer_once(personal_data):
    request, people, _ = personal_data
    people["new"].referrers = ["引流甲", "引流乙"]
    people["new"].referrer = "引流甲、引流乙"
    second = service.analyze(request, query().model_copy(update={"referrer_id": "b"}))
    assert second["summary"]["引流人数"] == 2
    assert {row["id"] for row in second["breakdown"]["traffic"][0]["customers"]} == {"new", "other"}
    organizations, _, _ = service.scope(request)
    organizations[0].member_ids.append("b")
    result = service.analyze(request, PrincipalQuery(organization_id="org", date_from=date(2026, 1, 1), date_to=date(2026, 1, 31)))
    assert result["summary"]["引流人数"] == 2
    groups = {group["label"]: group for group in result["breakdown"]["traffic"]}
    assert {row["id"] for row in groups["引流甲"]["customers"]} == {"new"}
    assert {row["id"] for row in groups["引流乙"]["customers"]} == {"new", "other"}
    assert overview_metrics(result["breakdown"], [])["traffic_count"] == 2


def test_missing_selection_is_empty_instead_of_all_clients(personal_data):
    request, _, _ = personal_data
    result = service.analyze(request, query().model_copy(update={"referrer_id": ""}))
    assert result["summary"]["引流人数"] == result["summary"]["交易笔数"] == result["summary"]["活动参与次数"] == 0


@pytest.mark.parametrize("referrer_id", ["missing", "new", "b"])
def test_unauthorized_referrer_cannot_be_requested_directly(personal_data, referrer_id):
    request, _, permissions = personal_data
    permissions["principal_scope"] = "own"
    with pytest.raises(HTTPException) as error:
        service.analyze(request, query().model_copy(update={"referrer_id": referrer_id}))
    assert error.value.status_code == 403


def test_both_metadata_modes_have_same_positive_referrers(personal_data):
    request, _, _ = personal_data
    assert api.metadata(request, lite=True)["referrers"] == api.metadata(request)["referrers"]
    assert {c["id"] for c in api.metadata(request, lite=True)["referrers"]} == {"a", "b"}


def test_people_options_include_all_three_roles_and_respect_permissions(personal_data, monkeypatch):
    request, people, permissions = personal_data
    people["handler"] = person("handler", "只承接")
    people["inviter"] = person("inviter", "邀约人")
    people["old"].referrer_handler = "只承接"
    lite = api.metadata(request, lite=True)
    assert lite["handlers"] == api.metadata(request)["handlers"]
    assert {item["id"]: item["count"] for item in lite["handlers"]} == {"a": 2, "handler": 1, "inviter": 3}
    assert {item["id"] for item in lite["referrers"]} == {"a", "b"}
    assert lite["people"] == api.metadata(request)["people"]
    assert {item["id"]: item["count"] for item in lite["people"]} == {"a": 3, "b": 1, "handler": 1, "inviter": 3}
    assert lite["organization_referrer_settings"]["org"]["referrer_mode"] == "member"
    handler_query = query(person_view="handler").model_copy(update={"referrer_id": "handler"})
    assert service.analyze(request, handler_query)["summary"]["承接人数"] == 0  # 没有交接日期
    assert service.analyze(request, handler_query)["summary"]["交易笔数"] == 1
    inviter_query = handler_query.model_copy(update={"referrer_id": "inviter", "person_view": "inviter"})
    assert overview_metrics(service.analyze(request, inviter_query)["breakdown"], [])["initiated_times"] == 3
    for selected in ("handler", "inviter"):
        for view in ("referral", "handler", "inviter"):
            result = service.analyze(request, query(person_view=view).model_copy(update={"referrer_id": selected}))
            assert result["summary"].get("引流人数", 0) == 0
    permissions["principal_person_scope"] = "own"
    monkeypatch.setattr(service.account_service, "get_account", lambda _: NS(owner="只承接"))
    assert [item["id"] for item in api.metadata(request, lite=True)["handlers"]] == ["handler"]
    assert [item["id"] for item in api.metadata(request, lite=True)["people"]] == ["handler"]
    with pytest.raises(HTTPException) as error:
        service.analyze(request, inviter_query)
    assert error.value.status_code == 403
    permissions["principal_scope"] = "own"
    assert api.metadata(request, lite=True)["handlers"] == []


def test_person_views_scope_handoff_invitations_bookings_and_deals(personal_data, monkeypatch):
    request, people, _ = personal_data
    original_visits = service.visit_service.list_basic_visits
    visits = [v for v in original_visits(set(people)) if v.customer_id != "other"]
    next(visit for visit in visits if visit.id == "visit-old").created_at = "2026-01-09"
    visits.extend([
        NS(id="early-booking", customer_id="other", visit_date="2026-01-31", created_at="2025-12-31",
           cancelled=True, arrived=False, referrer_handler="引流甲"),
        NS(id="future-booking", customer_id="new", visit_date="2026-02-02", created_at="2025-12-31T16:20:00Z",
           cancelled=True, arrived=False, referrer_handler="引流甲"),
        NS(id="another-inviter", customer_id="new", visit_date="2026-01-20", created_at="2026-01-18",
           cancelled=False, arrived=True, referrer_handler="引流乙"),
        NS(id="before-handoff", customer_id="old", visit_date="2026-01-23", created_at="2026-01-10T01:30:00Z",
           cancelled=True, arrived=False, referrer_handler="引流乙"),
        NS(id="after-handoff", customer_id="old", visit_date="2026-02-03", created_at="2026-01-11",
           cancelled=False, arrived=False, referrer_handler="引流乙"),
    ])
    monkeypatch.setattr(service.visit_service, "list_basic_visits", lambda ids: [v for v in visits if v.customer_id in ids])
    people["old"].referrer_handler = "引流甲"
    people["old"].handoff = NS(handler="引流甲", assigned_at="2026-01-10T02:00:00Z")
    people["old"].handoff_history = [NS(handler="引流甲", assigned_at="2025-12-31T16:00:00Z"),
                                     NS(handler="引流甲", assigned_at="2026-01-05"),
                                     NS(handler="引流乙", assigned_at="2026-01-10")]
    people["a"].referrer_handler = "引流甲"
    people["other"].referrer_handler = "引流乙"
    people["other"].handoff_history = [NS(handler="引流甲", assigned_at="2026-01-20")]
    collect = service.collect_data

    def collect_with_previous_order(*args, **kwargs):
        orgs, permissions, events, courses = collect(*args, **kwargs)
        previous = {**next(event for event in events if event["customer_id"] == "old"),
                    "date": "2026-01-09", "id": "previous-order"}
        return orgs, permissions, [*events, previous], courses

    def classify(events, **_):
        for event in events:
            event["purchase_rule_keys"] = ["experience"] if event["id"] == "previous-order" else ["conversion"]

    monkeypatch.setattr(service, "collect_data", collect_with_previous_order)
    monkeypatch.setattr(service.upsell_config_service, "rules_configured", lambda: True)
    monkeypatch.setattr(service.upsell_config_service, "classify_visible_events", classify)
    referral_query = query(person_view="referral")
    handler_query = query(person_view="handler")
    referral = service.analyze(request, referral_query)
    handler = service.analyze(request, handler_query)
    inviter_query = query(person_view="inviter")
    inviter = service.analyze(request, inviter_query)
    referral_metrics = overview_metrics(referral["breakdown"], [])
    handler_metrics = overview_metrics(handler["breakdown"], [])
    assert referral["summary"]["引流人数"] == handler["summary"]["承接人数"] == 1
    assert referral_metrics["initiated_times"] == 6
    assert referral_metrics["booking"] == {"times": 4, "people": 2, "cancel_times": 1, "cancel_people": 1}
    assert handler_metrics["initiated_times"] == 4 and handler_metrics["initiated_people"] == 2
    assert handler_metrics["initiated_cancel_times"] == 1
    assert handler_metrics["booking"] == {"times": 3, "people": 2, "cancel_times": 1, "cancel_people": 1}
    assert {group["key"]: (group["initiated_count"], group["invite_count"]) for group in handler["breakdown"]["invite_traffic"]} == {
        "引流甲": (3, 2), "未配置": (1, 1),
    }
    inviter_metrics = overview_metrics(inviter["breakdown"], [])
    assert inviter_metrics["initiated_times"] == 2 and inviter_metrics["initiated_people"] == 1
    assert inviter_metrics["booking"] == {"times": 2, "people": 2, "cancel_times": 1, "cancel_people": 1}
    assert inviter["breakdown"]["traffic"] == []
    assert handler_metrics["traffic_deals"] == 1
    funnel = handler_metrics["traffic_funnel"]
    assert (funnel["invited"], funnel["arrived"], funnel["cancelled"], funnel["next_month"]) == (1, 1, 0, 1)
    assert funnel["experience"] == 0
    details = {"overview_detail": "invite_records", "arrival_view": "date"}
    assert {row["id"] for row in detail_page(inviter["breakdown"], inviter_query.model_copy(update=details))["items"]} == {
        "visit-new", "early-booking",
    }
    initiated_details = {**details, "invite_view": "initiated", "detail_picks": ["traffic:引流甲"]}
    assert {row["id"] for row in detail_page(inviter["breakdown"], inviter_query.model_copy(update=initiated_details))["items"]} == {
        "visit-new", "future-booking",
    }
    assert overview_metrics(inviter["breakdown"], ["traffic:引流乙"])["booking"]["times"] == 1
    assert overview_metrics(handler["breakdown"], ["inviter:引流乙"])["initiated_times"] == 2
    traffic = detail_page(handler["breakdown"], handler_query.model_copy(update={"overview_detail": "traffic"}))["items"]
    assert [(row["id"], row["handoff_date"]) for row in traffic] == [("old", "2026-01-10")]
    assert {row["customer_id"] for row in service.analyze(request, query(person_view="handler", tab="orders"))["items"]} == {"old", "a"}
    assert handler["summary"]["交易笔数"] == 3
    assert {row["customer_id"] for row in service.analyze(request, query(person_view="inviter", tab="orders"))["items"]} == {"new", "other"}
    assert {row["customer_id"] for row in service.analyze(request, query(person_view="referral", tab="orders"))["items"]} == {"old", "new"}
    rows = summary_rows(handler, handler_query, "traffic")
    assert rows[:2] == [["总数", "承接人数", "1 人"], ["总数", "成交总计", "1 笔"]]
    assert any(row[0] == "承接漏斗" for row in rows)
    # 当前同名交接的日期优先，有日期但超出周期不能回溯选择旧记录。
    people["old"].handoff.assigned_at = "2026-02-01"
    assert service.analyze(request, handler_query)["summary"]["承接人数"] == 0
    people["old"].handoff = None
    fallback = service.analyze(request, handler_query)["breakdown"]["traffic"]
    assert fallback[0]["customers"][0]["handoff_date"] == "2026-01-05"


def test_pc_person_view_is_isolated_in_cache_paginated_and_exported(personal_data, monkeypatch, client):
    _, people, _ = personal_data
    people["old"].referrer_handler = "引流甲"
    people["old"].handoff = NS(handler="引流甲", assigned_at="2026-01-10")
    people["old"].card_status = "有卡"
    monkeypatch.setattr(api, "audit", lambda *_a, **_k: None)
    monkeypatch.setattr(api, "_xlsx_response", lambda _sheet, headers, rows, filename, **kwargs: {
        "headers": headers, "rows": rows, "filename": filename, "summary": kwargs["summary_rows"],
    })
    criteria = query(compact_overview=True).model_dump(mode="json", exclude_unset=True)

    def post(path, **updates):
        response = client.post(f"/api/principal/{path}", json={**criteria, **updates})
        assert response.status_code == 200, response.text
        return response.json()

    omitted = post("query")
    referral = post("query", person_view="referral")
    handler = post("query?first_traffic_page=true", person_view="handler")
    inviter = post("query", person_view="inviter")
    assert omitted["overview_metrics"]["initiated_times"] == referral["overview_metrics"]["initiated_times"] == 2
    assert post("query", overview_detail="invite_records", invite_view="initiated", arrival_view="date")["overview_detail"]["total"] == 2
    explicit = post("query", person_view="referral", overview_detail="invite_records", invite_view="initiated", arrival_view="date")
    assert {row["customer_id"] for row in explicit["overview_detail"]["items"]} == {"new", "old"}
    assert handler["first_traffic_page"]["items"][0]["handoff_date"] == "2026-01-10"
    assert inviter["overview_metrics"]["booking"]["people"] == 2
    assert handler["overview_metrics"]["booking"]["people"] == 1
    detail = post("query", person_view="handler", overview_detail="traffic", detail_picks=["card_status:有卡"], page_size=1)
    assert [row["id"] for row in detail["overview_detail"]["items"]] == ["old"]
    empty = post("query", person_view="handler", overview_detail="traffic", detail_picks=["traffic:引流乙"])
    assert empty["overview_detail"]["total"] == 0
    exported = post("export", person_view="handler", export_view="traffic")
    assert exported["filename"].startswith("承接人数_")
    assert exported["headers"][:2] == ["昵称", "交接日期"]
    assert [row[:2] for row in exported["rows"]] == [["历史客户", "2026-01-10"]]
    assert exported["summary"][1] == ["总数", "成交总计", "1 笔"]


def test_inviter_facets_metrics_pages_and_export_follow_the_same_picks(personal_data, monkeypatch, client):
    _, people, _ = personal_data
    monkeypatch.setattr(principal_query_cache, "_entries", OrderedDict())
    monkeypatch.setattr(service.member_identity_service, "list_identities", lambda: [
        NS(name="已取消"), NS(name="398卡"), NS(name="未到店"),
    ])
    people["new"].referrers = ["引流甲", "引流乙"]
    people["new"].member_type = "398卡"
    people["old"].member_type = "未到店"
    people["blank"] = person("blank", "未归属客户")
    people["excluded"] = person("excluded", "其他身份客户", "引流甲")
    people["excluded"].member_type = "已取消"

    def visit(vid, cid, created, booking, *, cancelled=False, inviter="引流甲"):
        return NS(id=vid, customer_id=cid, created_at=created, visit_date=booking,
                  cancelled=cancelled, arrived=not cancelled, referrer_handler=inviter)

    visits = [
        visit("first", "new", "2026-01-14", "2026-01-15"),
        visit("cancelled", "new", "2026-01-15", "2026-01-17", cancelled=True),
        visit("next-month", "new", "2026-01-20", "2026-02-02", cancelled=True),
        visit("old", "old", "2026-01-18", "2026-01-19"),
        visit("booking-only", "other", "2025-12-31", "2026-01-20", cancelled=True),
        visit("blank", "blank", "2026-01-24", "2026-01-25"),
        visit("excluded", "excluded", "2026-01-24", "2026-01-26"),
        visit("different-inviter", "old", "2026-01-27", "2026-01-28", inviter="引流乙"),
    ]
    monkeypatch.setattr(service.visit_service, "list_basic_visits", lambda ids: [row for row in visits if row.customer_id in ids])
    monkeypatch.setattr(service.visit_service, "first_arrival_dates", lambda ids: {
        cid: day for cid, day in {"new": "2026-01-15", "old": "2025-12-01"}.items() if cid in ids
    })
    monkeypatch.setattr(api, "audit", lambda *_a, **_k: None)
    monkeypatch.setattr(api, "_xlsx_response", lambda _sheet, headers, rows, _filename, **kwargs: {
        "rows": [dict(zip(headers, row)) for row in rows], "summary": kwargs["summary_rows"],
    })
    criteria = query(person_view="inviter", compact_overview=True).model_dump(mode="json", exclude_unset=True)

    def post(path, **updates):
        response = client.post(f"/api/principal/{path}", json={**criteria, **updates})
        assert response.status_code == 200, response.text
        return response.json()

    def counts(data, key):
        return {item["key"]: item["count"] for item in data["breakdown"]["invite_filters"][key]}

    unfiltered = post("query")
    assert counts(unfiltered, "traffic") == {"未配置": 1, "引流甲": 5, "引流乙": 3}
    assert counts(unfiltered, "booking_traffic") == {"未配置": 1, "引流甲": 4, "引流乙": 3}
    assert counts(unfiltered, "identity")["未配置"] == 1
    assert counts(unfiltered, "booking_identity")["未配置"] == 2
    assert list(counts(unfiltered, "traffic"))[0] == list(counts(unfiltered, "booking_traffic"))[0] == "未配置"
    assert list(counts(unfiltered, "identity")) == list(counts(unfiltered, "booking_identity")) == ["未到店", "398卡", "已取消", "未配置"]
    alpha = post("query?customer_age=invite", breakdown=["traffic:引流甲"])
    assert alpha["overview_metrics"]["initiated_times"] == 5
    assert alpha["overview_metrics"]["booking"]["times"] == 4
    assert alpha["customer_age"]["booking"]["people"] == {"new": 2, "old": 1, "unknown": 0}
    assert counts(alpha, "identity") == {"398卡": 1, "未到店": 1, "已取消": 1}
    beta = post("query", detail_picks=["traffic:引流乙"])
    assert beta["overview_metrics"]["initiated_times"] == 3
    assert beta["overview_metrics"]["booking"]["times"] == 3
    assert counts(beta, "identity") == {"398卡": 1}
    identities = ["identity:398卡", "identity:未到店"]
    assert post("query", breakdown=identities)["overview_metrics"]["initiated_people"] == 2
    picks = ["traffic:引流甲", *identities]
    combined = post("query?customer_age=invite", breakdown=picks, detail_picks=picks)
    metrics = combined["overview_metrics"]
    assert [metrics[key] for key in ("initiated_times", "initiated_people", "initiated_cancel_times", "initiated_cancel_people")] == [4, 2, 2, 1]
    assert metrics["booking"] == {"times": 3, "people": 2, "cancel_times": 1, "cancel_people": 1}
    assert counts(combined, "traffic") == {"引流甲": 4, "引流乙": 3}
    assert counts(combined, "booking_traffic") == {"引流甲": 3, "引流乙": 2}
    assert counts(combined, "identity") == counts(combined, "booking_identity") == counts(alpha, "identity")
    assert combined["customer_age"]["initiated"]["times"] == {"new": 2, "old": 2, "unknown": 0}
    assert combined["customer_age"]["booking"]["cancel_times"] == {"new": 1, "old": 0, "unknown": 0}
    assert post("query", breakdown=["traffic:未配置", "identity:398卡"])["overview_metrics"]["booking"]["times"] == 0

    for view, ids in (("initiated", {"first", "cancelled", "next-month", "old"}),
                      ("arrive", {"first", "cancelled", "old"})):
        detail = {"overview_detail": "invite_records", "invite_view": view, "arrival_view": "date"}
        pages = [post("query", **detail, breakdown=picks, page=page, page_size=2)["overview_detail"] for page in (1, 2)]
        assert pages[0]["total"] == len(ids)
        assert {row["id"] for page in pages for row in page["items"]} == ids
        export = post("export", export_view="invite_records", invite_view=view, arrival_view="date",
                      detail_picks=picks, export_columns=["name", "identity"])
        assert len(export["rows"]) == len(ids)
        assert {row["会员身份"] for row in export["rows"]} == {"398卡", "未到店"}
        total_label = "发起邀约数" if view == "initiated" else "本期预约次数"
        assert ["总数", total_label, f"{len(ids)} 次"] in export["summary"]
        inviter_label = "邀约人 · 发起邀约" if view == "initiated" else "邀约人 · 预约"
        assert [inviter_label, f"引流甲 {len(ids)} 次", ""] in export["summary"]
        identity_summary = next(row[1] for row in export["summary"] if row[0] == "会员身份")
        assert set(identity_summary.splitlines()) == {"398卡 1 人", "未到店 1 人"}


@pytest.mark.parametrize("person_view", [None, "handler"])
def test_organization_and_handler_invite_identity_filters_follow_config_and_inviter(personal_data, monkeypatch, client, person_view):
    _, people, _ = personal_data
    monkeypatch.setattr(principal_query_cache, "_entries", OrderedDict())
    people["old"].member_type = "未到店"
    people["new"].member_type = "398卡"
    people["other"].referrer = "引流甲"
    for cid in ("old", "new", "other"):
        people[cid].referrer_handler = "引流甲"
    monkeypatch.setattr(service.member_identity_service, "list_identities", lambda: [NS(name="398卡"), NS(name="未到店")])
    visits = [
        NS(id="cross-month", customer_id="old", created_at="2026-01-20", visit_date="2026-02-01", referrer_handler="邀约丙"),
        NS(id="a-visit", customer_id="new", created_at="2026-01-20", visit_date="2026-01-21", referrer_handler="邀约丙"),
        NS(id="b-visit", customer_id="new", created_at="2026-01-18", visit_date="2026-01-19", referrer_handler="邀约丁"),
        NS(id="other", customer_id="other", created_at="2026-01-17", visit_date="2026-01-18", referrer_handler="邀约丙", cancelled=True),
    ]
    monkeypatch.setattr(service.visit_service, "list_basic_visits", lambda ids: [visit for visit in visits if visit.customer_id in ids])
    monkeypatch.setattr(api, "audit", lambda *_a, **_k: None)
    monkeypatch.setattr(api, "_xlsx_response", lambda _sheet, headers, rows, _filename, **kwargs: {
        "rows": [dict(zip(headers, row)) for row in rows], "summary": kwargs["summary_rows"],
    })
    criteria = {"compact_overview": True, "date_from": "2026-01-01", "date_to": "2026-01-31"}
    if person_view:
        criteria.update(scope_type="person", referrer_id="a", person_view=person_view)

    def post(endpoint, **updates):
        response = client.post(f"/api/principal/{endpoint}", json={**criteria, **updates})
        assert response.status_code == 200, response.text
        return response.json()

    picks = ["inviter:邀约丙", "identity:398卡", "identity:未到店"]
    response = post("query?customer_age=invite", breakdown=picks, detail_picks=picks)
    facets = response["breakdown"]["invite_filters"]
    assert [item["key"] for item in facets["identity"]] == ["未到店", "398卡", "未配置"]
    assert [(item["key"], item["count"]) for item in facets["booking_identity"]] == [("398卡", 1), ("未配置", 1)]
    assert response["overview_metrics"]["initiated_times"] == 2
    assert response["overview_metrics"]["booking"]["times"] == 1
    assert response["customer_age"]["booking"]["times"]["new"] == 1

    for view, expected in (("initiated", {"cross-month", "a-visit"}), ("arrive", {"a-visit"})):
        detail = post("query", overview_detail="invite_records", invite_view=view, arrival_view="date", detail_picks=picks)
        assert {item["id"] for item in detail["overview_detail"]["items"]} == expected
        exported = post("export", export_view="invite_records", invite_view=view, arrival_view="date",
                        detail_picks=picks, export_columns=["name", "identity"])
        assert len(exported["rows"]) == len(expected)
        assert all("邀约丁" not in row[1] for row in exported["summary"] if row[0].startswith("邀约人"))


def test_pc_invite_filters_can_select_more_than_sixteen_membership_identities():
    picks = ["traffic:引流甲", *(f"identity:身份{i}" for i in range(17))]
    for view in ("handler", "inviter"):
        assert query(person_view=view, breakdown=picks, detail_picks=picks).detail_picks == picks
    assert PrincipalQuery(breakdown=picks, detail_picks=picks).detail_picks == picks
    with pytest.raises(ValidationError):
        query(person_view="referral", breakdown=picks)


@pytest.mark.parametrize("values", [{"scope_type": "person", "organization_id": "org"},
                                    {"scope_type": "person", "tab": "conversion"}, {"referrer_id": "a"}])
def test_conflicting_scope_inputs_are_rejected(values):
    with pytest.raises(ValidationError):
        PrincipalQuery(**values)


def test_person_arrival_export_includes_historical_referrals_and_excludes_other_people(personal_data, monkeypatch):
    request, _, _ = personal_data
    monkeypatch.setattr(api, "audit", lambda *_a, **_k: None)
    monkeypatch.setattr(api, "_xlsx_response", lambda _sheet, headers, rows, _file, **_kwargs: {"headers": headers, "rows": rows})
    exported = api.export(query(export_view="invite_arrivals", export_columns=["name"]), request)
    assert exported["headers"] == ["昵称"]
    assert {row[0] for row in exported["rows"]} == {"历史客户", "本期客户"}


@pytest.fixture
def personal_courses(personal_data, monkeypatch):
    import json

    request, people, permissions = personal_data
    # 使用真实课程汇总入口，核对多人同课、只有案主、未到场和不可见组织的边界。
    permissions["principal_views"] = {"organization": False, "person": True}
    monkeypatch.setattr(service, "collect_data", collect_course_data)
    organizations, _, _ = service.scope(request)
    hidden_org = NS(id="hidden", name="不可见组织", member_ids=[])
    monkeypatch.setattr(service.organization_service, "list_organizations", lambda: [*organizations, hidden_org])
    monkeypatch.setattr(course_service, "list_courses", lambda: [NS(id="course", organization_id="org"), NS(id="hidden", organization_id="hidden")])
    monkeypatch.setattr(course_type_service, "list_course_types", lambda: [])
    monkeypatch.setattr(service.project_deduction_service, "list_deductions", lambda: [])
    monkeypatch.setattr(service.project_deduction_service, "coarse_customer_ids_by_activity", lambda: {("class", "shared"): {"new", "other"}})
    monkeypatch.setattr(service, "PRODUCTS", ())

    def activity(aid, **values):
        return NS(**{"id": aid, "date": "2026-01-15", "course_id": "course", "course_type": "读书交流",
                     "activity_name": "读书会", "name": "觉醒游戏", "teacher_ids": ["a"], "participant_ids": [],
                     "withdrawn_participant_ids": [], "groups": [], "owner_id": "", "description": "",
                     "is_deleted": False, "membership_deduction_count": 2, **values})

    classes = [activity("shared", participant_ids=["old", "new", "other", "a"]),
               activity("unrelated", teacher_ids=["b"], participant_ids=["new", "other", "a"]),
               activity("absent", teacher_ids=["b"], participant_ids=["new"], date="2026-01-16"),
               activity("taught-without-referred-clients", participant_ids=["other"]),
               activity("previous", participant_ids=["old"], date="2025-12-31"),
               activity("hidden", participant_ids=["old"], course_id="hidden"),
               activity("deleted", participant_ids=["new"], is_deleted=True)]
    games = [activity("owner", owner_id="old", participant_ids=["other", "a"])]
    energy = [activity("parts", owner_id="old", description=json.dumps([{"id": "old", "count": 2}, {"id": "other", "count": 4}]))]
    monkeypatch.setattr(statistics, "COURSE_ACTIVITY_TYPES", (
        ("class", "沙龙活动", lambda: classes), ("gcs", "觉醒游戏", lambda: games), ("eks", "能量结", lambda: energy),
    ))
    monkeypatch.setattr(service.visit_service, "get_arrived_customer_ids_by_date", lambda: {day: set(people) for day in ("2025-12-31", "2026-01-15")})
    return request


def test_person_courses_count_shared_session_once_and_scope_names_and_service_people(personal_courses):
    result = service.analyze(personal_courses, query())
    assert result["summary"]["课程数"] == 4
    assert result["summary"]["课时数"] == 6
    assert result["summary"]["到场人数"] == result["summary"]["到场人次"] == 2
    assert result["summary"]["服务案主人次"] == 2
    assert result["summary"]["服务参与人次"] == 2
    rows = {row["id"]: row for row in result["items"]}
    assert set(rows) == {"class:shared", "class:taught-without-referred-clients", "gcs:owner", "eks:parts"}
    salon = rows["class:shared"]
    assert salon["participants"] == 2
    assert {person["id"] for person in salon["new_people"] + salon["old_people"]} == {"old", "new"}
    assert salon["coarse_people"] == [{"id": "new", "name": "本期客户"}]
    assert rows["gcs:owner"]["owner"] == rows["eks:parts"]["owner"] == "历史客户"
    assert "部位数｜2 处" in "\n".join(rows["eks:parts"]["details"])
    assert all("其他客户" not in "\n".join(row["details"]) for row in rows.values())
    salon_stats = next(item for item in result["breakdown"]["courses"]["by_type"] if item["key"] == "沙龙活动")
    assert salon_stats["count"] == 2 and salon_stats["people"] == salon_stats["visits"] == 2
    # 活动名称是「读书会」，二级统计按沙龙类型「读书交流」。
    assert [(item["key"], item["label"], item["organization"]) for item in salon_stats["subtypes"]] == [
        ("读书交流｜俱乐部", "读书交流", "俱乐部"),
    ]
    assert "读书会" not in salon_stats["subtypes"][0]["label"]


def test_all_three_views_share_teaching_but_use_their_own_participation_cohort(personal_courses):
    _, people, _ = service.scope(personal_courses)
    people["old"].referrer_handler = "引流甲"
    classes = next(load() for kind, _label, load in statistics.COURSE_ACTIVITY_TYPES if kind == "class")
    next(course for course in classes if course.id == "unrelated").achiever_id = "a"
    expected = {"referral": {"old", "new"}, "handler": {"old"}, "inviter": {"new", "other"}}
    for view, participants in expected.items():
        result = service.analyze(personal_courses, query(person_view=view))
        assert {row["id"] for row in result["items"]} == {
            "class:shared", "class:taught-without-referred-clients", "gcs:owner", "eks:parts",
        }
        assert result["summary"]["课程数"] == 4
        assert result["summary"]["课时数"] == 6
        assert result["summary"]["服务总人数"] == 3
        assert result["summary"]["服务人次"] == 8
        details = detail_page(result["breakdown"], query(person_view=view, overview_detail="participation"))
        assert {row["id"] for row in details["items"]} == participants


def test_person_course_filters_participant_view_and_export_share_scope(personal_courses):
    result = service.analyze(personal_courses, query(breakdown=["type:沙龙活动"]))
    expected = {"class:shared", "class:taught-without-referred-clients"}
    assert {row["id"] for row in result["items"]} == expected
    typed = service.analyze(personal_courses, query(breakdown=["type:沙龙活动", "course:读书交流｜俱乐部"]))
    assert {row["id"] for row in typed["items"]} == expected
    titled = service.analyze(personal_courses, query(breakdown=["type:沙龙活动", "course:读书会｜俱乐部"]))
    assert titled["items"] == []
    participants = service.analyze(personal_courses, query(course_view="participant", participant_scope="internal"))
    assert {row["customer_id"] for row in participants["items"]} == {"old", "new"}
    assert service.analyze(personal_courses, query(course_view="participant", participant_scope="external"))["items"] == []
    exported = service.analyze(personal_courses, query(breakdown=["type:沙龙活动"]), export=True)
    assert exported["items"] == result["items"]


def test_person_course_history_is_limited_to_referred_clients_and_visible_organizations(personal_courses):
    history = query(tab="courses", course_view="participant", customer_id="old", participant_history_organization_id="org")
    result = service.analyze(personal_courses, history)
    assert {row["course_id"] for row in result["items"]} == {"class:shared", "gcs:owner", "eks:parts"}
    assert {row["participant_role"] for row in result["items"]} == {"案主", "参与者"}
    for cid in ("other", "a"):
        hidden = service.analyze(personal_courses, history.model_copy(update={"customer_id": cid}))
        assert hidden["total"] == 0 and hidden["items"] == []
    with pytest.raises(HTTPException) as error:
        service.analyze(personal_courses, history.model_copy(update={"referrer_id": "unknown"}))
    assert error.value.status_code == 403
    with pytest.raises(HTTPException) as error:
        service.analyze(personal_courses, history.model_copy(update={"participant_history_organization_id": "hidden"}))
    assert error.value.status_code == 403


def test_person_own_only_limits_metadata_queries_and_export(personal_data, monkeypatch):
    request, _, permissions = personal_data
    permissions.update(principal_person_scope="own", principal_views={"organization": False, "person": True})
    monkeypatch.setattr(service.account_service, "get_account", lambda _: NS(owner="引流甲", roles=["超级管理员"], role="超级管理员"))
    for lite in (True, False):
        meta = api.metadata(request, lite=lite)
        assert meta["scope_types"] == ["person"]
        assert [row["id"] for row in meta["referrers"]] == ["a"]
    assert service.analyze(request, query())["summary"]["引流人数"] == 1
    for export in (False, True):
        with pytest.raises(HTTPException) as error:
            service.analyze(request, query().model_copy(update={"referrer_id": "b"}), export=export)
        assert error.value.status_code == 403
    with pytest.raises(HTTPException) as error:
        service.analyze(request, PrincipalQuery())
    assert error.value.status_code == 403


def test_all_people_still_follows_organization_scope(personal_data, monkeypatch):
    request, _, permissions = personal_data
    permissions.update(principal_scope="own", principal_person_scope="all")
    assert [row["id"] for row in api.metadata(request, lite=True)["referrers"]] == ["a"]
    # 本人为乙但不在可见组织的引流范围，“仅自己”不会越过组织授权。
    permissions["principal_person_scope"] = "own"
    monkeypatch.setattr(service.account_service, "get_account", lambda _: NS(owner="引流乙"))
    assert api.metadata(request, lite=True)["referrers"] == []
    with pytest.raises(HTTPException):
        service.analyze(request, query().model_copy(update={"referrer_id": "b"}))


@pytest.mark.parametrize("owner", ["", "不存在"])
def test_own_person_without_matching_account_never_falls_back_to_all(personal_data, monkeypatch, owner):
    request, _, permissions = personal_data
    permissions["principal_person_scope"] = "own"
    monkeypatch.setattr(service.account_service, "get_account", lambda _: NS(owner=owner))
    assert api.metadata(request, lite=True)["referrers"] == []
    with pytest.raises(HTTPException):
        service.analyze(request, query())


def test_disabled_person_is_hidden_and_rejected_for_query_and_export(personal_data):
    request, _, permissions = personal_data
    permissions["principal_views"] = {"organization": True, "person": False}
    assert api.metadata(request, lite=True)["scope_types"] == ["organization"]
    assert api.metadata(request, lite=True)["referrers"] == []
    for export in (False, True):
        with pytest.raises(HTTPException) as error:
            service.analyze(request, query(), export=export)
        assert error.value.status_code == 403
    assert service.analyze(request, PrincipalQuery())["summary"]


def test_no_scope_cannot_query_either_view(personal_data):
    request, _, permissions = personal_data
    permissions["principal_views"] = {"organization": False, "person": False}
    assert api.metadata(request, lite=True)["scope_types"] == []
    for candidate in (query(), PrincipalQuery()):
        with pytest.raises(HTTPException) as error:
            service.analyze(request, candidate)
        assert error.value.status_code == 403


def test_statistics_permissions_preserve_legacy_and_old_client_saves(monkeypatch):
    from app.api.position_permissions import EditPermissionUpdate
    from app.services import position_edit_permission_service as permissions
    from app.services import position_permission_service as pages

    monkeypatch.setattr(pages, "_permissions", {role: ["principal"] for role in ("统计测试", "仅组织", "个人全部")})
    monkeypatch.setattr(permissions, "_permissions", {})
    saved = {}
    monkeypatch.setattr(permissions, "save_item", lambda _file, key, value: saved.update({key: value}))
    legacy = permissions._normalize_permissions({"principal_scope": "own"})
    assert legacy["principal_views"] == {"organization": True, "person": True}
    assert legacy["principal_person_scope"] == "all"
    configured = permissions.set_permissions("统计测试", {"principal_views": {"organization": False, "person": True}, "principal_person_scope": "own"})
    assert saved["统计测试"] == configured
    old_payload = EditPermissionUpdate(principal_scope="own").model_dump(exclude_none=True)
    updated = permissions.set_permissions("统计测试", old_payload)
    assert updated["principal_views"] == configured["principal_views"]
    assert updated["principal_person_scope"] == "own"
    permissions.set_permissions("仅组织", {"principal_views": {"organization": True, "person": False}, "principal_person_scope": "all"})
    merged = permissions.get_permissions(["统计测试", "仅组织"])
    assert merged["principal_views"] == {"organization": True, "person": True}
    assert merged["principal_person_scope"] == "own"
    # 未开通统计页面的角色，保留的默认配置不能放大当前角色的本人限制。
    permissions.set_permissions("无统计页面", {})
    limited = permissions.get_permissions(["统计测试", "无统计页面"])
    assert limited["principal_person_scope"] == "own"
    assert limited["principal_views"] == {"organization": False, "person": True}
    permissions.set_permissions("个人全部", {"principal_person_scope": "all"})
    assert permissions.get_permissions(["统计测试", "个人全部"])["principal_person_scope"] == "all"
    assert permissions.get_permissions("超级管理员")["principal_views"] == {"organization": True, "person": True}


def test_own_person_with_ambiguous_owner_is_denied(personal_data, monkeypatch):
    request, people, permissions = personal_data
    permissions["principal_person_scope"] = "own"
    people["duplicate"] = person("duplicate", "同名昵称")
    people["duplicate"].name = people["a"].name = "同名归属人"
    monkeypatch.setattr(service.account_service, "get_account", lambda _: NS(owner="同名归属人"))
    assert api.metadata(request, lite=True)["referrers"] == []
    with pytest.raises(HTTPException):
        api.export(query(), request)


def test_statistics_permission_audit_uses_readable_labels():
    from app.middleware.operation_logging import _format_edit_permission_changes

    changes = _format_edit_permission_changes({}, {
        "principal_scope": "own", "principal_person_scope": "own",
        "principal_views": {"organization": False, "person": True},
    })
    assert "数据统计个人范围(所有人→仅自己)" in changes
    assert "数据统计组织/俱乐部范围(关闭)" in changes
