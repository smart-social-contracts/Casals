"""Unit tests for smoke test helpers."""

from __future__ import annotations

import os
import sys

import pytest

SRC = os.path.join(os.path.dirname(__file__), "..", "src")
sys.path.insert(0, SRC)

import smoke  # noqa: E402
from smoke import (  # noqa: E402
    check_smoke_response,
    run_smoke_test_gen,
    smoke_call_arg_candid,
    validate_smoke_test,
)


class TestValidateSmokeTest:
    def test_none_ok(self):
        validate_smoke_test(None)

    def test_valid(self):
        validate_smoke_test({"method": "greet"})

    def test_missing_method(self):
        with pytest.raises(ValueError, match="method"):
            validate_smoke_test({})

    def test_blank_method(self):
        with pytest.raises(ValueError, match="method"):
            validate_smoke_test({"method": "  "})

    @pytest.mark.parametrize("method", ["__shell__", "  __shell__", "__get_candid_interface_tmp_hack", "__x"])
    def test_a_method_that_begins_with_two_underscores_is_refused(self, method):
        with pytest.raises(ValueError, match="may not begin with '__'"):
            validate_smoke_test({"method": method, "arg": "anything"})

    @pytest.mark.parametrize("method", [["greet"], {"name": "greet"}, 7])
    def test_a_method_that_is_not_text_is_refused(self, method):
        with pytest.raises(ValueError, match="must be text"):
            validate_smoke_test({"method": method})

    def test_an_application_method_with_underscores_inside_is_allowed(self):
        validate_smoke_test({"method": "health_check__v2"})


class TestRunSmokeTest:
    def test_a_stored_smoke_test_on_a_double_underscore_method_makes_no_call(self, monkeypatch):
        calls = []
        monkeypatch.setattr(smoke.ic, "call_raw", lambda *a: calls.append(a), raising=False)
        gen = run_smoke_test_gen("ryjl3-tyaaa-aaaaa-aaaba-cai", {"method": "__shell__", "arg": "print(1)"})
        with pytest.raises(ValueError, match="may not begin with '__'"):
            next(gen)
        assert calls == []


class TestCheckSmokeResponse:
    def test_must_contain_pass(self):
        ok, err = check_smoke_response("Hello, probe!", must_contain="Hello, probe")
        assert ok and not err

    def test_must_contain_fail(self):
        ok, err = check_smoke_response("nope", must_contain="Hello")
        assert not ok and "missing" in err

    def test_must_not_contain_fail(self):
        ok, err = check_smoke_response("Hello error", must_not_contain="error")
        assert not ok and "forbidden" in err

    def test_both_checks(self):
        ok, _ = check_smoke_response("Hello, probe!", must_contain="probe", must_not_contain="fail")
        assert ok


class TestSmokeCallArgCandid:
    def test_empty_arg_unit(self, monkeypatch):
        monkeypatch.setattr(
            "smoke.ic.candid_encode",
            lambda s: b"encoded:" + s.encode(),
        )
        assert smoke_call_arg_candid("") == b"encoded:()"
        assert smoke_call_arg_candid("  ") == b"encoded:()"

    def test_text_arg(self, monkeypatch):
        monkeypatch.setattr(
            "smoke.ic.candid_encode",
            lambda s: s.encode(),
        )
        assert smoke_call_arg_candid('say "hi"') == b'("say \\"hi\\"")'
