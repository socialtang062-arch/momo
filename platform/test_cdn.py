"""Test the CDN addresses.

The pictures and the videos are served through the CDN, and every
address carries a signature (TypeA) that the CDN checks.  A wrong
signature means the CDN answers 403 and the picture does not show up,
so the way the signature is made has to be exactly right.

The check below is the one the CDN does:

    md5(path-timestamp-rand-0-key)  ==  the md5hash in the URL
"""

import hashlib
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from platform import config, storage_service


_KEY = "abcd1234efgh5678"


def _with_cdn(base="https://cdn.example.com", key=_KEY):
    """Turn the CDN on (and off again afterwards)."""
    config.ENV["CDN_BASE_URL"] = base
    config.ENV["CDN_AUTH_KEY"] = key
    return base, key


def _without_cdn():
    config.ENV.pop("CDN_BASE_URL", None)
    config.ENV.pop("CDN_AUTH_KEY", None)


def test_the_signature_is_the_one_the_cdn_expects():
    """The md5 is made over path-timestamp-rand-0-key."""
    _with_cdn()
    try:
        path = "/generated/p_test/shot1.png"
        sign = storage_service.cdn_sign(path)
        ts, rand, uid, digest = sign.split("-")
        # The CDN does exactly this.
        raw = f"{path}-{ts}-{rand}-{uid}-{_KEY}"
        assert hashlib.md5(raw.encode()).hexdigest() == digest, \
            "the signature does not match what the CDN computes"
        assert uid == "0", "the third part of the signature must be 0"
        print("  ok  the signature is the one the CDN expects")
    finally:
        _without_cdn()


def test_the_address_carries_the_signature():
    """The address has the ?sign=... at the end."""
    _with_cdn()
    try:
        url = storage_service.cdn_url("generated/p_test/shot1.png")
        assert url.startswith(
            "https://cdn.example.com/generated/p_test/shot1.png"), \
            f"wrong address: {url}"
        assert "?sign=" in url, f"the signature is missing: {url}"
        sign = url.split("?sign=")[1]
        assert len(sign.split("-")) == 4, f"the signature is wrong: {sign}"
        print("  ok  the address carries the signature")
    finally:
        _without_cdn()


def test_the_signature_changes_over_time():
    """Two addresses made at different times are not the same."""
    _with_cdn()
    try:
        path = "/generated/p_test/shot1.png"
        first = storage_service.cdn_sign(path)
        # The time is taken from the clock, so a second call gives a
        # different timestamp (and so a different signature).
        import time as _time
        _time.sleep(1.1)
        second = storage_service.cdn_sign(path)
        assert first != second, "the signature does not change with the time"
        print("  ok  the signature changes with the time")
    finally:
        _without_cdn()


def test_no_cdn_means_no_signature():
    """Without the CDN there is no signed address."""
    _without_cdn()
    assert storage_service.cdn_enabled() is False
    assert storage_service.cdn_url("generated/p_test/shot1.png") == ""
    print("  ok  without the CDN there is no signed address")


def test_public_url_uses_the_cdn():
    """The address of a file goes through the CDN."""
    base, key = _with_cdn()
    try:
        url = storage_service.public_url(
            "platform/workspace/generated/p_test/shot1.png", "p_test",
            local_url="/files/generated/p_test/shot1.png")
        assert url.startswith(base), f"the CDN is not used: {url}"
        assert "?sign=" in url, f"the signature is missing: {url}"
        print("  ok  the address of a file goes through the CDN")
    finally:
        _without_cdn()


def test_public_url_falls_back_to_the_server():
    """Without the CDN the local address is used."""
    _without_cdn()
    url = storage_service.public_url(
        "platform/workspace/generated/p_test/shot1.png", "p_test",
        local_url="/files/generated/p_test/shot1.png")
    assert url == "/files/generated/p_test/shot1.png", \
        f"the local address is not used: {url}"
    print("  ok  without the CDN the local address is used")


def main():
    print("CDN 签名测试")
    tests = [
        test_the_signature_is_the_one_the_cdn_expects,
        test_the_address_carries_the_signature,
        test_the_signature_changes_over_time,
        test_no_cdn_means_no_signature,
        test_public_url_uses_the_cdn,
        test_public_url_falls_back_to_the_server,
    ]
    failed = 0
    for test in tests:
        try:
            test()
        except AssertionError as exc:
            print(f"  FAIL {test.__name__}: {exc}")
            failed += 1
        except Exception as exc:  # noqa: BLE001
            print(f"  ERR  {test.__name__}: {type(exc).__name__}: {exc}")
            failed += 1
    if failed:
        print(f"\n{failed} 个测试没过")
        return 1
    print("\n全部通过")
    return 0


if __name__ == "__main__":
    sys.exit(main())
