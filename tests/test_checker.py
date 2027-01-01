"""Offline, invented checker cases; run with python -m unittest discover -s tests."""
import copy
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'decision_agent'))
from evaluator import evaluate
from planner import allocate, candidates, decision_metric


class Evidence:
    def __init__(self, rows):
        self.rows = rows
    def performance(self, case):
        return self.rows
    def brief(self, campaign):
        return ('synthetic_brief', '')


def fixture():
    case = dict(case_id='synthetic_case', campaign_id='synthetic_campaign', as_of='2040-01-10',
                question='Invented scenario.', budget_usd='100', incentive_cost_usd='0',
                outcome_value_usd='0', objective='cost_per_confirmed_outcome',
                success_event='signup', secondary_metric='complaint_rate', secondary_operator='<=',
                secondary_limit_pct='5', decision_deadline='2040-01-20')
    rows = []
    for name, count in [('eligible', 10), ('missing', None)]:
        report = dict(reported_on='2040-01-01', settles_on='2040-01-01')
        rows.append(dict(scope=dict(scope_id=name, eligible=True, max_spend_usd=100, region=name),
            delivery=dict(delivery_id='delivery_'+name, delivery_date='2040-01-01', spend_usd=50),
            ad=dict(ad_id='ad_'+name, ad_source='campaign', media_path='synthetic_'+name+'.png',
                    ad_copy='Invented copy', cta='Learn more'), reference_only=False,
            limit=dict(limit_id='limit_'+name, max_spend_usd=None, remaining_capacity=None,
                       reported_on='2040-01-01', reason='Standard approval'),
            outcome=dict(report, report_id='outcome_'+name, count=count) if count is not None else None,
            secondary=dict(report, report_id='secondary_'+name, numerator=1, denominator=100),
            routing_audit=None, funnel=[], other_outcomes=[], segments=[], tests=[]))
    options = list(candidates(case, rows))
    allocations, balance = allocate(case, options)
    refs = {'synthetic_brief'}
    for r in rows:
        refs.update([r['scope']['scope_id'], r['ad']['ad_id'], r['ad']['media_path'],
                     r['delivery']['delivery_id'], r['limit']['limit_id'], r['secondary']['report_id']])
        if r['outcome']:
            refs.add(r['outcome']['report_id'])
    plan = dict(allocations_json=allocations, unallocated_budget_usd=balance,
                decision_metrics_json=[decision_metric(case, o) for o in options],
                evidence_refs_json=[dict(source_id=r) for r in refs], comparisons_json=[])
    trace = dict(evidence=copy.deepcopy(rows), brief='synthetic_brief', model_errors=[])
    return case, plan, trace, Evidence(rows)


class CheckerTests(unittest.TestCase):
    def setUp(self):
        self.case, self.plan, self.trace, self.evidence = fixture()
    def check(self):
        return evaluate(self.case, self.plan, self.trace, self.evidence)
    def assert_result(self, verdict, message):
        result = self.check()
        self.assertEqual(result['verdict'], verdict, result)
        self.assertTrue(any(message in x for x in result['issues'] + result['review']), result)
    def test_valid_control(self):
        self.assertEqual(self.check()['verdict'], 'pass')
    def test_funded_missing_outcome_is_rejected(self):
        self.plan['allocations_json'] = [dict(scope=dict(scope_id='missing'), ad_variant_id='ad_missing', allocation_usd=10)]
        self.plan['unallocated_budget_usd'] = 90
        self.assert_result('fail', 'Unsupported allocation')
    def test_missing_allocation_amount_rejected(self):
        del self.plan['allocations_json'][0]['allocation_usd']
        self.assert_result('fail', 'Malformed allocation')
    def test_missing_allocation_scope_rejected(self):
        self.plan['allocations_json'][0]['scope'] = None
        self.assert_result('fail', 'Malformed allocation')
    def test_missing_allocations_rejected(self):
        del self.plan['allocations_json']
        self.assert_result('fail', 'Missing or invalid allocations_json')
    def test_invalid_money_rejected(self):
        for amount in (None, 'NaN', 'Infinity', 'not money', '1.001'):
            with self.subTest(amount=amount):
                self.plan['allocations_json'][0]['allocation_usd'] = amount
                self.assert_result('fail', 'Invalid or non-cent money amount')
    def test_extreme_amount_rejected_without_decimal_overflow(self):
        self.plan['allocations_json'][0]['allocation_usd'] = '1e1000000'
        self.assert_result('fail', 'Money amount outside case budget')
    def test_malformed_comparison_details_rejected(self):
        for comparison in (dict(status='analyzed', arms=[]), dict(status='proposed', arms=[])):
            with self.subTest(comparison=comparison):
                self.plan['comparisons_json'] = [comparison]
                self.assert_result('fail', 'Malformed')
    def test_missing_case_field_rejected(self):
        del self.case['budget_usd']
        self.assert_result('fail', 'Missing required case field')
    def test_nullable_optional_values_are_allowed(self):
        self.case['incentive_cost_usd'] = None
        self.case['outcome_value_usd'] = None
        self.assertEqual(self.check()['verdict'], 'pass')
    def test_malformed_observations_rejected(self):
        self.trace['placement_observations'] = None
        self.assert_result('fail', 'Malformed placement_observations')
    def test_string_amount_in_ranking_is_supported(self):
        row = self.evidence.rows[1]
        row['outcome'] = dict(report_id='outcome_missing', count=2, reported_on='2040-01-01', settles_on='2040-01-01')
        self.trace['evidence'] = copy.deepcopy(self.evidence.rows)
        self.plan['evidence_refs_json'].append(dict(source_id='outcome_missing'))
        options = list(candidates(self.case, self.evidence.rows))
        self.plan['decision_metrics_json'] = [decision_metric(self.case, o) for o in options]
        self.plan['allocations_json'] = [dict(scope=dict(scope_id='eligible'), ad_variant_id='ad_eligible', allocation_usd='20.00'),
                                         dict(scope=dict(scope_id='missing'), ad_variant_id='ad_missing', allocation_usd='80.00')]
        self.plan['unallocated_budget_usd'] = '0.00'
        self.assert_result('fail', 'Stronger supported allocation')
    def test_missing_trace_evidence_rejected(self):
        del self.trace['evidence']
        self.assert_result('fail', 'Missing or malformed trace evidence')
    def test_missing_error_record_requires_review(self):
        del self.trace['model_errors']
        self.assert_result('review', 'Model error record missing')
    def test_model_error_requires_review(self):
        self.trace['model_errors'] = ['synthetic error']
        self.assert_result('review', 'Model/media tool error')
    def test_malformed_error_record_rejected(self):
        self.trace['model_errors'] = None
        self.assert_result('fail', 'Malformed model error record')
    def test_malformed_metric_reference_and_comparison_rejected(self):
        for key, value, message in [('decision_metrics_json', [{}], 'Malformed decision metric'),
                                    ('evidence_refs_json', [None], 'Malformed evidence reference'),
                                    ('comparisons_json', [{}], 'Malformed comparison')]:
            with self.subTest(key=key):
                original = self.plan[key]
                self.plan[key] = value
                self.assert_result('fail', message)
                self.plan[key] = original

if __name__ == '__main__':
    unittest.main()
