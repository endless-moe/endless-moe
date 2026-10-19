import pytest

from endless_moe.lib.network import IPV6_CLIENT_PREFIX, client_network


def test_ipv6_prefix() -> None:
    assert IPV6_CLIENT_PREFIX == 64


@pytest.mark.parametrize(
    ("host", "network"),
    [
        ("203.0.113.7", "203.0.113.7"),
        ("2001:db8:1:2:3:4:5:6", "2001:db8:1:2::/64"),
        ("2001:DB8:1:2::1", "2001:db8:1:2::/64"),
        ("::ffff:203.0.113.7", "203.0.113.7"),
        ("testclient", "testclient"),
        ("", ""),
    ],
)
def test_client_network(host: str, network: str) -> None:
    assert client_network(host) == network


def test_ipv6_same_64_shares_network() -> None:
    assert client_network("2001:db8::1") == client_network("2001:db8::ffff:ffff:ffff:ffff")
    assert client_network("2001:db8::1") != client_network("2001:db8:0:1::1")
