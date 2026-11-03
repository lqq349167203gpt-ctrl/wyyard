"""邀约名单包含所有状态，人数按客户去重。"""
from types import SimpleNamespace

from app.services.principal_mobile_service import overview_metrics
from app.services.principal_response_service import detail_page
from app.services.principal_service import _traffic_visit_stats


def test_all_invitation_states_and_repeated_customer():
    customers = []
    for i, status in enumerate(['arrived', 'no_show', 'cancelled']):
        records = [{'id': f'v{i}', 'arrive_date': '2026-11-25', 'status': status, 'status_label': status}]
        if i == 1:
            records.append({**records[0], 'id': 'repeat', 'arrive_date': '2026-11-30'})
        customers.append({'id': str(i), 'name': str(i), 'referral_date': '2025-01-01',
                          'invite_visits': records, 'arrival_records': records if i == 0 else [],
                          'arrive_count': int(i == 0), 'no_show_count': 2 if i == 1 else 0,
                          'cancel_count': int(i == 2), 'invite_count': 0 if i == 2 else len(records)})
    breakdown = {'traffic': [], 'invite_traffic': [{'label': '引流人', 'customers': customers},
                                                 {'label': '第二引流人', 'customers': customers}]}
    query = SimpleNamespace(detail_picks=[], overview_detail='invite_arrivals', arrival_view='customer',
                            detail_sort_by='', page=1, page_size=20)
    result = detail_page(breakdown, query)
    assert result['total'] == 3
    assert {item['id'] for item in result['items']} == {'0', '1', '2'}
    assert overview_metrics(breakdown, [])['invite']['invited_count'] == {'times': 4, 'people': 3}
    query.arrival_view = 'date'
    assert detail_page(breakdown, query)['total'] == 4
    query.arrival_view = 'date_group'
    assert detail_page(breakdown, query)['total'] == 2


def test_month_end_invitation_included():
    visits = [SimpleNamespace(customer_id='old', visit_date=day, cancelled=False, arrived=False)
              for day in ['2026-10-31', '2026-11-01', '2026-11-30', '2026-12-01']]
    stats, _, _ = _traffic_visit_stats(visits, '2026-11-01', '2026-11-30')
    assert stats['old']['initiated'] == 2
