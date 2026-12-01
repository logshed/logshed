"""
Tests for regex validator and bounded user-pattern execution utilities.
"""

import logging
import re
import time
import pytest
from app.core.regex_validator import (
    USER_REGEX_MAX_PATTERN_LENGTH,
    check_regex_safety,
    compile_user_pattern,
    safe_regex_search,
    validate_regex_pattern,
    get_user_regex_timeout_counts,
    reset_user_regex_timeout_stats,
    user_pattern_search,
)


class TestRegexValidator:
    """Test suite for regex pattern validation and safe bounded execution."""

    @pytest.mark.parametrize(
        "pattern",
        [
            r"(GET|POST)+",
            r"(a|b)+",
            r"(info|warn|error)+",
            r"(foo|bar|baz)*",
            r"^\[(INFO|WARN|ERROR)\]",
            r"status=(200|201|204)",
            r"user_\d+",
            r".*",
            r"[a-zA-Z0-9_-]+",
            r"(a+)+$",
            r"(a|a)+$",
        ],
    )
    def test_valid_patterns_pass_validation(self, pattern: str):
        """Verify syntactically valid patterns within the length limit pass validation."""
        is_valid, err = check_regex_safety(pattern)
        assert is_valid is True
        assert err is None
        validate_regex_pattern(pattern)
        compiled = compile_user_pattern(pattern)
        assert compiled is not None

    def test_pattern_exceeding_max_length_is_rejected(self):
        """Verify patterns longer than the maximum allowed length are refused."""
        too_long = "a" * (USER_REGEX_MAX_PATTERN_LENGTH + 1)
        is_valid, err = check_regex_safety(too_long)
        assert is_valid is False
        assert "maximum length" in (err or "").lower()
        with pytest.raises(ValueError):
            compile_user_pattern(too_long)

    def test_invalid_syntax_is_rejected(self):
        """Verify patterns with invalid regex syntax are refused."""
        is_valid, err = check_regex_safety("[unclosed")
        assert is_valid is False
        assert "invalid" in (err or "").lower()

    def test_safe_regex_search_matches_and_non_matches(self):
        """Verify safe_regex_search returns accurate boolean match results."""
        assert safe_regex_search(r"(GET|POST)+", "GET /api/v1 200") is True
        assert safe_regex_search(r"(GET|POST)+", "PUT /api/v1 200") is False
        assert safe_regex_search(r"(info|warn|error)+", "warn: disk full") is True
        assert safe_regex_search(r"(a|b)+", "cccaabbbccc") is True

    def test_safe_regex_search_precompiled_pattern(self):
        """Verify precompiled patterns match directly without string validation."""
        pat = re.compile(r"error:\s*\d+", re.IGNORECASE)
        assert safe_regex_search(pat, "System error: 500 occurred") is True
        assert safe_regex_search(pat, "All systems operational") is False

    def test_safe_regex_search_empty_input(self):
        """Verify safe_regex_search handles empty string inputs safely."""
        assert safe_regex_search(r"abc", "") is False
        assert safe_regex_search(re.compile(r"abc"), "") is False

    def test_safe_regex_search_bounded_length(self):
        """Verify candidate strings are truncated to 16,384 characters."""
        long_prefix = "x" * 16384
        long_msg = long_prefix + "target_word"
        assert safe_regex_search(r"target_word", long_msg) is False
        assert safe_regex_search(r"^x+", long_msg) is True

    def test_safe_regex_search_bounded_timeout(self):
        """Verify execution timeout safely bounds backtracking searches."""
        backtracking_pat = re.compile(r"(a+)+$")
        candidate = "a" * 22 + "!"
        assert safe_regex_search(backtracking_pat, candidate, timeout=0.01) is False


class TestUserPatternTimeout:
    """User patterns run on the `regex` engine with a real per-match timeout."""

    @pytest.fixture(autouse=True)
    def _reset_stats(self):
        reset_user_regex_timeout_stats()
        yield
        reset_user_regex_timeout_stats()

    def test_slow_pattern_returns_no_match_within_bound(self, caplog):
        compiled = compile_user_pattern(r"(a|aa)+$", re.IGNORECASE)
        adversarial = "a" * 16383 + "!"
        assert len(adversarial) == 16384

        caplog.set_level(logging.WARNING, logger="app.core.regex_validator")
        started = time.monotonic()
        matched = user_pattern_search(compiled, adversarial, rule_label="alert rule 42")
        elapsed = time.monotonic() - started

        assert matched is False
        assert elapsed < 0.5
        assert get_user_regex_timeout_counts() == {"alert rule 42": 1}
        warnings = [r for r in caplog.records if "alert rule 42" in r.getMessage()]
        assert len(warnings) == 1
        assert warnings[0].levelno == logging.WARNING

    def test_timeout_warning_is_rate_limited_per_rule_but_counted(self, monkeypatch, caplog):
        compiled = compile_user_pattern(r"(a|aa)+$", re.IGNORECASE)
        monkeypatch.setattr("app.core.regex_validator.USER_REGEX_TIMEOUT", 0.005)
        adversarial = "a" * 4000 + "!"

        caplog.set_level(logging.WARNING, logger="app.core.regex_validator")
        for _ in range(3):
            assert user_pattern_search(compiled, adversarial, rule_label="drop rule 9") is False
        assert user_pattern_search(compiled, adversarial, rule_label="drop rule 10") is False

        counts = get_user_regex_timeout_counts()
        assert counts["drop rule 9"] == 3
        assert counts["drop rule 10"] == 1
        warned_9 = [r for r in caplog.records if "drop rule 9" in r.getMessage()]
        warned_10 = [r for r in caplog.records if "drop rule 10" in r.getMessage()]
        assert len(warned_9) == 1
        assert len(warned_10) == 1

    def test_safe_regex_search_has_no_thread_pool(self):
        import app.core.regex_validator as regex_validator

        assert not hasattr(regex_validator, "get_regex_executor")
        assert not hasattr(regex_validator, "ThreadPoolExecutor")

    def test_ordinary_patterns_match_case_insensitively(self):
        compiled = compile_user_pattern(r"failed password for \w+", re.IGNORECASE)
        assert user_pattern_search(compiled, "FAILED PASSWORD for root from 10.0.0.1") is True
        assert user_pattern_search(compiled, "Accepted password for root") is False
        inline = compile_user_pattern(r"(?i)disk\s+full")
        assert user_pattern_search(inline, "DISK   FULL on /var") is True

    def test_text_is_truncated_to_16k(self):
        compiled = compile_user_pattern(r"needle")
        assert user_pattern_search(compiled, "x" * 16384 + "needle") is False
        assert user_pattern_search(compiled, "x" * 16378 + "needle") is True

    @pytest.mark.parametrize(
        "raw, expected",
        [
            (None, 0.05),
            ("", 0.05),
            ("200", 0.2),
            ("12.5", 0.0125),
            ("0", 0.05),
            ("-5", 0.05),
            ("abc", 0.05),
            ("nan", 0.05),
        ],
    )
    def test_timeout_is_read_from_environment(self, monkeypatch, raw, expected):
        from app.core.regex_validator import read_user_regex_timeout

        if raw is None:
            monkeypatch.delenv("USER_REGEX_TIMEOUT_MS", raising=False)
        else:
            monkeypatch.setenv("USER_REGEX_TIMEOUT_MS", raw)
        assert read_user_regex_timeout() == pytest.approx(expected)


class TestRuleTimeoutTracker:
    """Per-rule sliding window of pattern timeouts."""

    class _FakePattern:
        pattern = "slow"

        def search(self, text, timeout=None):
            raise TimeoutError("injected")

    def test_on_timeout_callback_runs_for_each_timeout(self):
        from app.core.regex_validator import reset_user_regex_timeout_stats as _reset

        _reset()
        calls = []
        assert user_pattern_search(self._FakePattern(), "x", rule_label="probe", on_timeout=lambda: calls.append(1)) is False
        assert user_pattern_search(self._FakePattern(), "x", rule_label="probe", on_timeout=lambda: calls.append(1)) is False
        assert calls == [1, 1]
        _reset()

    def test_trips_once_at_threshold_within_window(self):
        from app.core.regex_validator import (
            RULE_TIMEOUT_DISABLE_THRESHOLD,
            RULE_TIMEOUT_DISABLE_WINDOW_SECONDS,
            RuleTimeoutTracker,
        )

        assert RULE_TIMEOUT_DISABLE_THRESHOLD == 20
        assert RULE_TIMEOUT_DISABLE_WINDOW_SECONDS == 300
        now = [1000.0]
        tracker = RuleTimeoutTracker(clock=lambda: now[0])
        results = [tracker.record(7) for _ in range(19)]
        assert not any(results)
        assert tracker.record(8) is False
        assert tracker.record(7) is True
        # Never reported twice for the same rule
        assert not any(tracker.record(7) for _ in range(50))
        assert tracker.has_tripped(7) is True
        assert tracker.has_tripped(8) is False

    def test_old_timeouts_leave_the_window(self):
        from app.core.regex_validator import RuleTimeoutTracker

        now = [0.0]
        tracker = RuleTimeoutTracker(clock=lambda: now[0])
        for _ in range(19):
            assert tracker.record(3) is False
        now[0] = 301.0
        for _ in range(19):
            assert tracker.record(3) is False
        assert tracker.record(3) is True

    def test_thresholds_are_patchable_module_constants(self, monkeypatch):
        import app.core.regex_validator as regex_validator

        monkeypatch.setattr(regex_validator, "RULE_TIMEOUT_DISABLE_THRESHOLD", 2)
        tracker = regex_validator.RuleTimeoutTracker(clock=lambda: 0.0)
        assert tracker.record(1) is False
        assert tracker.record(1) is True
