"""#490: Frozen technical indicator source validation.

Model accurately restates sourced frozen technical indicators (量比1.42x,
5日动能+3.50%) but gets rejected; vague text passes instead.
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
import pytest

from candidate_technical_evidence import (
    TechnicalEvidence,
    mask_indicator_names,
    mask_technical_facts,
    reject_unmatched_technical_numbers,
    technical_evidence_from_dict,
)


def _make_evidence() -> TechnicalEvidence:
    """Build a valid TechnicalEvidence with sourced facts."""
    payload = {
        'status': 'available',
        'scope': 'frozen_research',
        'source': 'research_snapshot',
        'as_of': '2026-11-06',
        'precision': 'day',
        'timestamp_source': 'bar_date',
        'research_date': '2026-11-06',
        'parameter_snapshot': {'version': 'v1', 'effective_from': '2026-11-06', 'fingerprint': 'a' * 64},
        'facts': [
            {'key': 'volume_ratio', 'value': 1.42, 'unit': 'ratio', 'period': 'source_defined'},
            {'key': 'ret5_pct', 'value': 3.50, 'unit': 'percent', 'period': '5_trading_days'},
        ],
        'issues': [],
    }
    now = datetime(2026, 11, 7, 10, 0, 0, tzinfo=timezone(timedelta(hours=8)))
    return technical_evidence_from_dict(payload, current=now)


class TestMaskTechnicalFactsConsumesSourcedNumbers:
    """mask_technical_facts should consume correctly sourced technical facts."""

    def test_volume_ratio_with_frozen_marker_is_consumed(self) -> None:
        """量比1.42倍 with 冻结研究 marker should be consumed, not rejected."""
        evidence = _make_evidence()
        text = '冻结研究量比1.42倍，说明当日放量。'
        result = mask_technical_facts(text, evidence)
        assert '1.42' not in result
        assert '量比' not in result
        assert '已核验的冻结技术事实' in result

    def test_ret5_pct_with_frozen_marker_is_consumed(self) -> None:
        """5日动能+3.50% with 冻结研究 marker should be consumed."""
        evidence = _make_evidence()
        text = '冻结研究5日动能3.50%，反映近期强势。'
        result = mask_technical_facts(text, evidence)
        assert '3.50' not in result
        assert '动能' not in result
        assert '已核验的冻结技术事实' in result

    def test_volume_ratio_without_frozen_marker_is_consumed(self) -> None:
        """量比1.42倍 without 冻结研究 marker should be auto-consumed (value matches source)."""
        evidence = _make_evidence()
        text = '量比1.42倍，说明当日放量。'
        result = mask_technical_facts(text, evidence)
        assert '1.42' not in result
        assert '量比' not in result
        assert '已核验的冻结技术事实' in result

    def test_ret5_without_frozen_marker_is_consumed(self) -> None:
        """5日动能3.50% without 冻结研究 marker should be auto-consumed."""
        evidence = _make_evidence()
        text = '5日动能3.50%，反映近期强势。'
        result = mask_technical_facts(text, evidence)
        assert '3.50' not in result
        assert '动能' not in result
        assert '已核验的冻结技术事实' in result

    def test_current_relabeling_still_rejected(self) -> None:
        """量比1.42倍 with 当前 label should still be rejected (cannot冒充当前指标)."""
        evidence = _make_evidence()
        text = '当前量比1.42倍，说明放量。'
        with pytest.raises(ValueError, match='冻结技术事实不能冒充当前指标'):
            mask_technical_facts(text, evidence)

    def test_wrong_value_is_rejected(self) -> None:
        """量比2.00倍 (wrong value) should raise."""
        evidence = _make_evidence()
        text = '冻结研究量比2.00倍。'
        with pytest.raises(ValueError, match='模型技术事实无来源或单位周期不符'):
            mask_technical_facts(text, evidence)

    def test_vague_text_passes(self) -> None:
        """Vague text without technical numbers should pass through unchanged."""
        evidence = _make_evidence()
        text = '量价依据需复核，等待确认。'
        result = mask_technical_facts(text, evidence)
        assert result == text


class TestRejectUnmatchedTechnicalNumbers:
    """reject_unmatched_technical_numbers catches unsourced technical numbers."""

    def test_volume_ratio_without_source_raises(self) -> None:
        """量比1.42x without being consumed should raise."""
        with pytest.raises(ValueError, match='模型技术事实无来源或单位周期不符'):
            reject_unmatched_technical_numbers('量比1.42x，需要关注。')

    def test_ret5_without_source_raises(self) -> None:
        """5日动能3.50% without being consumed should raise."""
        with pytest.raises(ValueError, match='模型技术事实无来源或单位周期不符'):
            reject_unmatched_technical_numbers('5日动能3.50%，趋势较强。')

    def test_vague_text_passes(self) -> None:
        """Vague text should pass."""
        reject_unmatched_technical_numbers('量价依据需复核。')

    def test_consumed_facts_do_not_raise(self) -> None:
        """After mask_technical_facts consumes sourced facts, reject should pass."""
        evidence = _make_evidence()
        text = '冻结研究量比1.42倍，5日动能3.50%。'
        masked = mask_technical_facts(text, evidence)
        # Should not raise since numbers were consumed
        reject_unmatched_technical_numbers(masked)


class TestActionTextGap:
    """#490 gap: action text loop does not call mask_technical_facts.

    The SYSTEM prompt says '技术数字只写在解释中，不写进actions.condition/invalidation'.
    But if a model puts technical numbers in action text, the action loop
    (candidate_discussion.py:175-189) only calls reject_unmatched_technical_numbers
    without first calling mask_technical_facts. This means correctly sourced
    technical numbers in action text are rejected even though they have a source.
    """

    def test_action_text_with_sourced_technical_number_is_rejected(self) -> None:
        """If model puts sourced technical number in action condition, it gets rejected.

        This is by design per SYSTEM prompt (技术数字不写进actions), but the
        gap is that the rejection is not distinguishable from a model that
        genuinely fabricated a number.
        """
        # Simulate what action loop does: mask_indicator_names then reject
        text = '冻结研究量比1.42倍时考虑。'
        masked_names = mask_indicator_names(text)
        # Action loop does NOT call mask_technical_facts, only reject
        with pytest.raises(ValueError, match='模型技术事实无来源或单位周期不符'):
            reject_unmatched_technical_numbers(masked_names)

    def test_summary_text_with_sourced_technical_number_passes(self) -> None:
        """Summary loop calls mask_technical_facts first, so sourced numbers pass."""
        evidence = _make_evidence()
        text = '冻结研究量比1.42倍，说明放量。'
        masked = mask_technical_facts(text, evidence)
        masked = mask_indicator_names(masked)
        # Should not raise
        reject_unmatched_technical_numbers(masked)
