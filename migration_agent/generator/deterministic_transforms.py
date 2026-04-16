from __future__ import annotations

import re


class DeterministicTransformer:
    """
    Applies cheap, reliable, rule-based transforms to source code
    before the LLM pass. Handles unambiguous mechanical changes.
    """

    def transform(self, source: str, migration_target: str) -> tuple[str, list[str]]:
        """
        Returns (transformed_source, list_of_applied_transforms).
        """
        applied: list[str] = []
        result = source

        if migration_target in ("python2-to-python3",):
            result, applied = self._python2_to_3(result)
        elif migration_target in ("flask-to-fastapi",):
            result, a = self._flask_common(result)
            applied.extend(a)
        elif migration_target in ("requests-to-httpx",):
            result, a = self._requests_to_httpx(result)
            applied.extend(a)

        return result, applied

    # ── Python 2 → 3 ─────────────────────────────────────────────────────────

    def _python2_to_3(self, source: str) -> tuple[str, list[str]]:
        applied: list[str] = []
        result = source

        # print statement → print()
        new = re.sub(r"^(\s*)print\s+((?![(]).*?)$", r"\1print(\2)", result, flags=re.MULTILINE)
        if new != result:
            applied.append("print-statement-to-function")
            result = new

        # dict.iteritems() → dict.items()
        for old, new_api in [
            ("iteritems()", "items()"),
            ("itervalues()", "values()"),
            ("iterkeys()", "keys()"),
        ]:
            new = result.replace(f".{old}", f".{new_api}")
            if new != result:
                applied.append(f"{old}-to-{new_api}")
                result = new

        # has_key → in operator  (simple cases)
        new = re.sub(r"(\w+)\.has_key\(([^)]+)\)", r"\2 in \1", result)
        if new != result:
            applied.append("has_key-to-in")
            result = new

        # unicode() → str()
        new = re.sub(r"\bunicode\(", "str(", result)
        if new != result:
            applied.append("unicode-to-str")
            result = new

        # basestring → str
        new = re.sub(r"\bbasestring\b", "str", result)
        if new != result:
            applied.append("basestring-to-str")
            result = new

        # long → int
        new = re.sub(r"\blong\(", "int(", result)
        if new != result:
            applied.append("long-to-int")
            result = new

        # xrange → range
        new = re.sub(r"\bxrange\(", "range(", result)
        if new != result:
            applied.append("xrange-to-range")
            result = new

        # except ExcType, var: → except ExcType as var:
        new = re.sub(r"except\s+(\w+(?:\.\w+)*),\s*(\w+)\s*:", r"except \1 as \2:", result)
        if new != result:
            applied.append("except-comma-to-as")
            result = new

        # Add from __future__ import annotations if not present and file uses type hints
        if "from __future__ import annotations" not in result and result.strip():
            result = "from __future__ import annotations\n" + result
            applied.append("add-future-annotations")

        return result, applied

    # ── Flask common renames ──────────────────────────────────────────────────

    def _flask_common(self, source: str) -> tuple[str, list[str]]:
        applied: list[str] = []
        result = source

        # jsonify(data) → data  (FastAPI returns dicts directly)
        # NOTE: complex cases left for LLM; only handle trivial "return jsonify(x)"
        new = re.sub(r"\breturn jsonify\(([^)]+)\)", r"return \1", result)
        if new != result:
            applied.append("return-jsonify-to-direct-return")
            result = new

        return result, applied

    # ── requests → httpx ─────────────────────────────────────────────────────

    def _requests_to_httpx(self, source: str) -> tuple[str, list[str]]:
        applied: list[str] = []
        result = source

        # import requests → import httpx
        new = re.sub(r"\bimport requests\b", "import httpx", result)
        if new != result:
            applied.append("import-requests-to-httpx")
            result = new

        # from requests import → from httpx import
        new = re.sub(r"from requests\b", "from httpx", result)
        if new != result:
            applied.append("from-requests-to-httpx")
            result = new

        # requests.get / requests.post / etc → httpx.get / httpx.post
        for method in ("get", "post", "put", "patch", "delete", "head", "options"):
            new = re.sub(rf"\brequests\.{method}\(", f"httpx.{method}(", result)
            if new != result:
                applied.append(f"requests.{method}-to-httpx")
                result = new

        # requests.Session() → httpx.Client()
        new = re.sub(r"\brequests\.Session\(\)", "httpx.Client()", result)
        if new != result:
            applied.append("requests.Session-to-httpx.Client")
            result = new

        return result, applied
