from __future__ import annotations

import pytest

from migration_agent.generator.deterministic_transforms import DeterministicTransformer


class TestDeterministicTransformer:
    def setup_method(self):
        self.t = DeterministicTransformer()

    # ── Python 2 → 3 ──────────────────────────────────────────────────────────

    def test_print_statement_to_function(self):
        source = "print 'hello world'"
        result, applied = self.t.transform(source, "python2-to-python3")
        assert "print(" in result
        assert "print-statement-to-function" in applied

    def test_iteritems_to_items(self):
        source = "for k, v in d.iteritems():\n    pass"
        result, applied = self.t.transform(source, "python2-to-python3")
        assert ".items()" in result
        assert "iteritems()-to-items()" in applied

    def test_itervalues_to_values(self):
        source = "for v in d.itervalues():\n    pass"
        result, applied = self.t.transform(source, "python2-to-python3")
        assert ".values()" in result

    def test_has_key_to_in(self):
        source = "if d.has_key('foo'):\n    pass"
        result, applied = self.t.transform(source, "python2-to-python3")
        assert "'foo' in d" in result
        assert "has_key-to-in" in applied

    def test_unicode_to_str(self):
        source = "x = unicode('hello')"
        result, applied = self.t.transform(source, "python2-to-python3")
        assert "str(" in result
        assert "unicode-to-str" in applied

    def test_basestring_to_str(self):
        source = "isinstance(x, basestring)"
        result, applied = self.t.transform(source, "python2-to-python3")
        assert "basestring" not in result
        assert "str" in result

    def test_xrange_to_range(self):
        source = "for i in xrange(10):\n    pass"
        result, applied = self.t.transform(source, "python2-to-python3")
        assert "range(" in result
        assert "xrange-to-range" in applied

    def test_except_comma_syntax(self):
        source = "try:\n    pass\nexcept ValueError, e:\n    pass"
        result, applied = self.t.transform(source, "python2-to-python3")
        assert "except ValueError as e:" in result
        assert "except-comma-to-as" in applied

    def test_long_to_int(self):
        source = "x = long(42)"
        result, applied = self.t.transform(source, "python2-to-python3")
        assert "int(" in result

    def test_adds_future_annotations(self):
        source = "def f(x: int) -> str:\n    return str(x)"
        result, applied = self.t.transform(source, "python2-to-python3")
        assert "from __future__ import annotations" in result
        assert "add-future-annotations" in applied

    def test_no_duplicate_future_annotations(self):
        source = "from __future__ import annotations\ndef f(): pass"
        result, applied = self.t.transform(source, "python2-to-python3")
        count = result.count("from __future__ import annotations")
        assert count == 1

    # ── Flask → FastAPI ────────────────────────────────────────────────────────

    def test_return_jsonify_to_direct(self):
        source = "def view():\n    return jsonify(data)"
        result, applied = self.t.transform(source, "flask-to-fastapi")
        assert "return data" in result
        assert "return-jsonify-to-direct-return" in applied

    # ── requests → httpx ──────────────────────────────────────────────────────

    def test_import_requests_to_httpx(self):
        source = "import requests\nr = requests.get('http://example.com')"
        result, applied = self.t.transform(source, "requests-to-httpx")
        assert "import httpx" in result
        assert "httpx.get(" in result

    def test_requests_session_to_client(self):
        source = "s = requests.Session()"
        result, applied = self.t.transform(source, "requests-to-httpx")
        assert "httpx.Client()" in result

    # ── Idempotency ────────────────────────────────────────────────────────────

    def test_idempotent_on_already_modern_code(self):
        source = "for k, v in d.items():\n    pass"
        result, applied = self.t.transform(source, "python2-to-python3")
        assert ".items()" in result
        assert ".iteritems()" not in result

    def test_unknown_target_returns_original(self):
        source = "x = 1"
        result, applied = self.t.transform(source, "unknown-target")
        assert result == source
        assert applied == []
