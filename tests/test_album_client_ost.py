from app.server.album_client import _has_ost


def test_has_ost_rejects_empty_and_osrt_and_accepts_real_ost():
    assert _has_ost("ost=1234567890abcdef") is True
    assert _has_ost("foo=1; ost=1234567890abcdef; x=y") is True
    assert _has_ost("ost=") is False
    assert _has_ost("osrt=1234567890abcdef") is False
    assert _has_ost("ost=short") is False
    assert _has_ost("") is False
