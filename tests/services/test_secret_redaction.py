from services.secret_redaction import redact_text, redact_value


def test_redacts_known_credentials_and_common_token_formats() -> None:
    text = "key=sk-test-secret Bearer abc.def.ghi github_pat_abcdefghijklmnopqrstuvwxyz"
    redacted = redact_text(text, secrets=["sk-test-secret"])
    assert "sk-test-secret" not in redacted
    assert "abc.def.ghi" not in redacted
    assert "github_pat_abcdefghijklmnopqrstuvwxyz" not in redacted
    assert redacted.count("[REDACTED]") >= 3


def test_redacts_secret_fields_recursively_without_changing_safe_metadata() -> None:
    value = {
        "api_key": "secret-value",
        "nested": [{"password": "p@ss", "status": "passed"}],
        "stdout": "Authorization: Bearer abc.def",
    }
    result = redact_value(value)
    assert result["api_key"] == "[REDACTED]"
    assert result["nested"][0]["password"] == "[REDACTED]"
    assert result["nested"][0]["status"] == "passed"
    assert "abc.def" not in result["stdout"]
