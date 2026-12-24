"""#494: AI strategy text premises should be itemized in background monitoring.

CandidateAction stores condition/invalidation as free text. When adopted, these
text premises are frozen into the contract's manual_checks as a single blob.
The monitoring notification renders them as one line, not itemized per premise.
"""
from __future__ import annotations

import candidate_monitor as monitor
import strategy_conditions as conditions


def _make_watch(condition: str, invalidation: str) -> dict:
    """Build a frozen watch with a condition contract."""
    contract = conditions.freeze_contract(
        prerequisite_ids=['market:not_weak:v1'],
        invalidation_ids=['market:weak:v1'],
        price_predicate={'price_ref': 'ref1', 'comparator': 'at_or_above',
                         'price': 10.0, 'source': 'tencent', 'as_of': '2026-11-06'},
        condition=condition,
        invalidation=invalidation,
        origin={'discussion_id': 'abc', 'action_index': 0, 'choice': 'pullback'},
    )
    return {
        'id': 'watch1', 'choice': 'pullback', 'status': 'active',
        'condition': condition, 'invalidation': invalidation,
        'price': 10.0, 'price_ref': 'ref1', 'comparator': 'at_or_above',
        'source_ref': {'price': 10.0, 'source': 'tencent', 'as_of': '2026-11-06'},
        'adopted_at': '2026-11-06T10:00:00+08:00',
        'discussion_id': 'abc', 'evidence_version': 'v1',
        'condition_contract': contract,
    }


class TestTextPremiseItemization:
    """Text premises in condition/invalidation should be itemized in monitoring output."""

    def test_multi_clause_condition_is_itemized(self) -> None:
        """A condition with multiple clauses should produce multiple lines in the notification."""
        watch = _make_watch(
            condition='等待量比回升至1.5以上；同时所属行业不再下跌。',
            invalidation='市场宽度转弱或所属行业转跌。',
        )
        batch = {
            'key': 'test', 'symbol': '600000', 'name': '浦发银行', 'version': 1,
            'watch': watch,
            'observation': {
                'state': 'price_watch', 'title': '已到观察价', 'detail': '当前10.5元',
                'reason': 'price', 'observed_at': '2026-11-07T10:00:00+08:00',
                'quote_as_of': '2026-11-07T10:00:00+08:00',
                'condition_checks': {
                    'schema_version': 1, 'mode': 'registered', 'summary': 'waiting',
                    'items': [
                        {'id': 'market:not_weak:v1', 'label': '市场宽度不再偏弱',
                         'role': 'prerequisite', 'status': 'met',
                         'value': 'neutral', 'detail': '当前有源方向与该条件相符',
                         'source': 'breadth', 'as_of': '2026-11-07'},
                        {'id': 'market:weak:v1', 'label': '市场宽度偏弱',
                         'role': 'invalidation', 'status': 'unmet',
                         'value': 'neutral', 'detail': '当前有源方向尚未符合该条件',
                         'source': 'breadth', 'as_of': '2026-11-07'},
                        {'id': 'quote:observed_price:v1', 'label': '报价达到或高于 10 元',
                         'role': 'price', 'status': 'met', 'value': 10.5,
                         'detail': '只核对已采用的报价比较', 'source': 'tencent', 'as_of': '2026-11-07'},
                        {'id': 'manual:price_volume:v1', 'label': '人工确认价格与量价前提',
                         'role': 'manual', 'status': 'manual_required', 'value': None,
                         'detail': '原观察条件：等待量比回升至1.5以上；同时所属行业不再下跌。；'
                                   '原失效说明：市场宽度转弱或所属行业转跌。'
                                   '。到价及方向匹配仍不能确认止跌、放量、突破有效或可以买入。',
                         'source': '', 'as_of': None},
                    ],
                    'digest': 'abc123',
                },
            },
        }
        markdown = monitor._render(batch)
        # The manual check detail should be split into separate premise lines
        assert '等待量比回升至1.5以上' in markdown
        assert '所属行业不再下跌' in markdown
        assert '市场宽度转弱' in markdown
        assert '所属行业转跌' in markdown

    def test_single_clause_condition_renders_cleanly(self) -> None:
        """A single-clause condition should render as one line."""
        watch = _make_watch(
            condition='等待量比回升至1.5以上。',
            invalidation='市场宽度转弱。',
        )
        batch = {
            'key': 'test', 'symbol': '600000', 'name': '浦发银行', 'version': 1,
            'watch': watch,
            'observation': {
                'state': 'price_watch', 'title': '已到观察价', 'detail': '当前10.5元',
                'reason': 'price', 'observed_at': '2026-11-07T10:00:00+08:00',
                'quote_as_of': '2026-11-07T10:00:00+08:00',
                'condition_checks': {
                    'schema_version': 1, 'mode': 'registered', 'summary': 'waiting',
                    'items': [
                        {'id': 'manual:price_volume:v1', 'label': '人工确认价格与量价前提',
                         'role': 'manual', 'status': 'manual_required', 'value': None,
                         'detail': '原观察条件：等待量比回升至1.5以上。；'
                                   '原失效说明：市场宽度转弱。'
                                   '。到价及方向匹配仍不能确认止跌、放量、突破有效或可以买入。',
                         'source': '', 'as_of': None},
                    ],
                    'digest': 'abc123',
                },
            },
        }
        markdown = monitor._render(batch)
        assert '等待量比回升至1.5以上' in markdown
        assert '市场宽度转弱' in markdown
