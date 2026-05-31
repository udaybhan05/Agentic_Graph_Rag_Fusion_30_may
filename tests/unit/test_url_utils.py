"""Unit tests for observability.url_utils.strip_otlp_path."""


from retrieval_agent.observability.url_utils import strip_otlp_path


def test_strips_v1_traces_suffix() -> None:
    assert strip_otlp_path("http://localhost:6006/v1/traces") == "http://localhost:6006"


def test_no_suffix_unchanged() -> None:
    assert strip_otlp_path("http://localhost:6006") == "http://localhost:6006"


def test_no_path_unchanged() -> None:
    assert strip_otlp_path("http://phoenix:6006") == "http://phoenix:6006"


def test_empty_string() -> None:
    assert strip_otlp_path("") == ""


def test_mid_path_not_stripped() -> None:
    """A /v1/traces that is not at the end must not be stripped."""
    url = "http://localhost:6006/v1/traces/extra"
    assert strip_otlp_path(url) == url


def test_https_with_suffix() -> None:
    assert strip_otlp_path("https://phoenix.example.com/v1/traces") == "https://phoenix.example.com"
